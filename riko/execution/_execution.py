# vim: sw=4:ts=4:expandtab
"""
Shared state and plan checks for the private sync/async executions.

An execution plan is a reusable structural snapshot of a workflow. Running it creates a
one-shot sync or async execution. Each keeps the exit stack and sync/async bridge that
scope a run's acquired resources and adapted work.
"""

from __future__ import annotations

from collections import Counter
from contextlib import (
    AsyncExitStack,
    ExitStack,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from contextvars import ContextVar
from functools import partial
from inspect import iscoroutine
from typing import TYPE_CHECKING, Any, ClassVar, Never, Self, overload

from attrs import Factory, define, field

from riko.bado._aiterutils import maybe_aclosing
from riko.bado._backend import CapacityLimiter, Event, lowlevel
from riko.bado._util import async_runner, asyncify
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError, PipelineStateError
from riko.base._funcutils import map_values, resolve_default
from riko.base._iterutils import log_failures, maybe_closing
from riko.definitions._context import Context
from riko.definitions._settings import DEF_EXECUTION_SETTINGS, ExecutionSettings
from riko.types._streams import is_item_or_iterable
from riko.types._workflow import parse_port

from ._adapt import select_embed
from ._prepared import ExecutionExtras, NodeInputs, PreparedSplitter
from ._provenance import PLACEHOLDER
from ._resource_acquisition import PassingGeneratorExit
from ._resource_view import ResourceView

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Mapping
    from contextlib import AbstractAsyncContextManager, AbstractContextManager

    from anyio import CapacityLimiter as Limiter
    from anyio.from_thread import BlockingPortal
    from anyio.lowlevel import RunVar

    from riko.bado._concurrent import StartSoon
    from riko.definitions._resource_definition import Resource, Values
    from riko.types._events import EventSink
    from riko.types._feed import AsyncEnvelopeStream, EnvelopeStream, _ItemEnvelope  # pyright: ignore[reportPrivateUsage]
    from riko.types._frozendict import FrozenWorkflowEdges
    from riko.types._workflow import OutputName, PortKey, PortName, ResourceName
    from riko.types._wrappers import Func

    from ._adapt import Drain, WorkerCall
    from ._prepared import ExecutionPlan, PreparedNode

type SyncExecSteps[T] = dict[PortKey, list[EnvelopeStream[T]]]
type AsyncExecSteps[T] = dict[PortKey, list[AsyncEnvelopeStream[T]]]
type Acquisition[T] = Acquired[T] | FailedAcquisition
type Acquisitions = dict[Resource[Any], Acquisition[Any]]

_budgets: RunVar[_ThreadBudget] | None = (
    None if lowlevel is None else lowlevel.RunVar("node_threads")
)
_enclosing: ContextVar[_Reservation | None] = ContextVar(
    "enclosing_reservation", default=None
)


@contextmanager
def lending_threads(reservation: _Reservation | None) -> Generator[None]:
    """
    Lends node threads to runs started in the block on the same event loop.

    Args:
        reservation: A run's node threads that the block builds or reads. When None,
            runs in the block borrow from whatever an outer block lends, if anything.

    """
    token = None if reservation is None else _enclosing.set(reservation)

    try:
        yield
    finally:
        if token is not None:
            _enclosing.reset(token)


def closing_unopened_seed(seed: object) -> AbstractContextManager[object]:
    """
    Closes a seed no run has opened when the block it guards exits.

    Closes an async closable seed without running, and an item or stream when it has a
    close. Any other value passes through untouched.

    Raises:
        InvalidPipelineError: If ``seed`` can only close asynchronously.

    """
    closer: AbstractContextManager[object]

    if iscoroutine(seed) or is_item_or_iterable(seed):
        closer = maybe_closing(seed)
    else:
        closer = nullcontext()

    return closer


def aclosing_unopened_seed(seed: object) -> AbstractAsyncContextManager[object]:
    """
    Closes a seed no run has opened when the async block it guards exits.

    The async twin of ``closing_unopened_seed``, which prefers the seed's ``aclose``.
    """
    closer: AbstractAsyncContextManager[object]

    if iscoroutine(seed) or is_item_or_iterable(seed):
        closer = maybe_aclosing(seed)
    else:
        closer = nullcontext()

    return closer


@contextmanager
def closing_unopened_seed_on_error(seed: object) -> Generator[None]:
    """Closes a seed no run has opened when the block it guards raises."""
    try:
        yield
    except BaseException:
        with closing_unopened_seed(seed):
            raise


@asynccontextmanager
async def aclosing_unopened_seed_on_error(seed: object) -> AsyncGenerator[None]:
    """Closes a seed no run has opened when the async block it guards raises."""
    try:
        yield
    except BaseException:
        async with aclosing_unopened_seed(seed):
            raise


class _NullEventSink:
    """Discards every emitted event."""

    __slots__ = ()

    def emit(self, event: object) -> None:
        """
        Discards an emitted execution event.

        Args:
            event: The event value produced during a run.

        """


_NULL_EVENT_SINK = _NullEventSink()
DEFAULT_ENVELOPES: tuple[_ItemEnvelope[object], ...] = (PLACEHOLDER,)
BRANCH_COUNT_MSG = "splitter node {!r} port {!r} yielded {} items than it read"
SHUTDOWN_MSG = "shutting down the execution"


@define(frozen=True, slots=True)
class Acquired[T]:
    """Holds a successfully acquired resource value for single-flight replay."""

    value: T

    def unwrap(self) -> T:
        """Replays the acquired value."""
        return self.value


@define(frozen=True, slots=True)
class FailedAcquisition:
    """Holds a failed acquisition so repeated use replays the same error."""

    error: BaseException

    def unwrap(self) -> Never:
        """Replays the acquisition's original error."""
        raise self.error


@define(eq=False)
class _ThreadBudget:
    """
    Shares one event loop's node threads among the executions running on it.

    A run takes every thread it may hold at once before it reads anything. No run waits
    for a thread while holding threads another run is waiting for. Named after AnyIO's
    ``CapacityLimiter``, whose tokens are node threads here. ``borrowed_tokens`` counts
    the threads each borrower (a task or an execution) holds.
    """

    total_tokens: int
    available_tokens: int = field(
        default=Factory(lambda self: self.total_tokens, takes_self=True), init=False
    )
    borrowed_tokens: Counter[object] = field(factory=Counter, init=False)
    _released: Event = field(factory=Event, init=False)

    async def acquire_on_behalf_of(
        self, count: int, borrower: object, loop_budget: _ThreadBudget | None = None
    ) -> _Reservation:
        """
        Waits until ``count`` node threads are free, then takes them all at once.

        Args:
            count: The number of node threads to take.
            borrower: What holds the threads.

        Keyword Args:
            loop_budget: The event loop's budget the threads count against (default:
                this budget).

        """
        while count and self.available_tokens < count:
            await self._released.wait()

        self.available_tokens -= count
        self.borrowed_tokens += Counter({borrower: count})
        return _Reservation(self, count, borrower, resolve_default(loop_budget, self))

    def release_on_behalf_of(self, count: int, borrower: object) -> None:
        """Gives back ``count`` node threads and wakes the runs waiting for them."""
        self.available_tokens += count
        self.borrowed_tokens -= Counter({borrower: count})
        released, self._released = self._released, Event()
        released.set()


@define(eq=False)
class _Reservation:
    """
    The node threads one run holds until its output stream closes.

    Attributes:
        ``limiter``: caps the run's node threads at the number it reserved. Is built on
            the event loop that reserves it.

        ``loop_budget``: The ``limiter`` reserving event loop's budget. The threads
            count against it even when they are borrowed from another reservation.

        ``lendable``: What a run started in this reservation's ``lending_threads``
            block on the same event loop borrows from (when its threads fit there).

    """

    budget: _ThreadBudget
    count: int
    borrower: object
    loop_budget: _ThreadBudget
    released: bool = field(default=False, init=False)
    limiter: Limiter = field(
        init=False,
        default=Factory(
            lambda self: CapacityLimiter(max(self.count, 1)), takes_self=True
        ),
    )
    lendable: _ThreadBudget = field(
        init=False,
        default=Factory(lambda self: _ThreadBudget(self.count), takes_self=True),
    )

    def release(self) -> None:
        """Gives the threads back to the budget. A repeated call does nothing."""
        if not self.released:
            self.released = True
            self.budget.release_on_behalf_of(self.count, self.borrower)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, *_: object
    ) -> None:
        self.release()


def _resolve_thread_budget() -> _ThreadBudget:
    """Finds the running event loop's node-thread budget and starts it on first use."""
    if _budgets is None:
        raise RuntimeError("anyio is required to run async executions")
    elif (budget := _budgets.get(None)) is None:
        budget = _ThreadBudget(config.node_threads)
        _budgets.set(budget)

    return budget


def _event_sink[S: (ExitStack[bool], AsyncExitStack[bool])](
    self: _BaseExecution[S],
) -> EventSink:
    return resolve_default(self.settings.event_sink, _NULL_EVENT_SINK)


events = Factory(_event_sink, takes_self=True)


@define(eq=False)
class _BaseExecution[S: (ExitStack[bool], AsyncExitStack[bool])]:
    """
    Shares the state and checks both executions run, plus their one worker-thread call.

    That covers the context and settings, the closed-state guard, synchronous
    exit-stack entry, cleanup-error reporting, the resolved-resource cache, resource-
    binding checks, input wiring, node-thread reservations, and ``run_sync``.
    ``run_sync`` runs a blocking callable on a worker thread from whichever event loop
    is running.
    """

    context: Context | None = None
    settings: ExecutionSettings = field(default=DEF_EXECUTION_SETTINGS, kw_only=True)
    events: EventSink = field(default=events, kw_only=True)
    _stack: S = field(init=False)
    _closing: bool = field(default=False, init=False)
    _cleanup_errors: list[Exception] = field(factory=list, init=False)
    _reported: bool = field(default=False, init=False)
    _acquired: Acquisitions = field(factory=dict, init=False)
    is_async: ClassVar[bool]

    def emit(self, event: object) -> None:
        """
        Dispatches ``event`` to the execution event sink.

        Args:
            event: The event value produced during a run.

        """
        self.events.emit(event)

    @property
    def _tee_start_soon(self) -> StartSoon | None:
        """Starts a tee's upstream reads in tasks of their own."""
        return None

    def _require_open(self, action: str) -> None:
        if self._closing:
            raise PipelineStateError("closing", action, subject="execution")

    def _resolve_plan(
        self, plan: ExecutionPlan
    ) -> tuple[ExecutionPlan, Context | None]:
        """
        Resolves the inputs and context a plan's nodes run under.

        The run's context is derived from the execution's. The execution's own context
        stays as given, so a later run of another plan resolves that plan's defaults
        rather than this run's values.
        """
        if plan.inputs is None:
            given = None if self.context is None else self.context.inputs
            _inputs = plan.workflow.resolve_inputs(given)
            _plan = plan if _inputs is None else plan.with_inputs(_inputs)
        else:
            _plan = plan

        if _plan.inputs is None:
            context = self.context
        else:
            given_context = resolve_default(self.context, Context())
            context = given_context.replace(inputs=_plan.inputs)

        return _plan, context

    def _record_failure(self, failure: Exception) -> None:
        """
        Saves a cleanup failure for the shutdown report.

        Logs instead if the execution has already reported its cleanup failures.
        """
        if self._reported:
            log_failures(SHUTDOWN_MSG, failure)
        else:
            self._cleanup_errors.append(failure)

    @contextmanager
    def _record_cleanup_errors(self) -> Generator[None]:
        """
        Records an error the block raises during cleanup.

        Once the execution has reported its cleanup failures, logs the error instead.
        """
        try:
            yield
        except Exception as error:  # noqa: BLE001
            self._record_failure(error)

    def _record_cleanup_error(self, func: Func[object], *args: object) -> None:
        """Runs a cleanup callback and saves its failure for the shutdown report."""
        with self._record_cleanup_errors():
            func(*args)

    def callback(self, func: Func[object], *args: object) -> None:
        """
        Registers a synchronous ``func`` to run during exit-stack unwind.

        Args:
            func: A cleanup callable invoked with ``args`` on shutdown.
            args: Positional arguments forwarded to ``func``.

        """
        self._require_open("add a callback to")
        self._stack.callback(self._record_cleanup_error, func, *args)

    async def run_sync[R, **P](
        self, func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """
        Runs a blocking sync callable on a worker thread from the running event loop.

        Args:
            func: A synchronous callable to run off the event loop.
            args: Positional arguments forwarded to ``func``.

        Keyword Args:
            kwargs: Keyword arguments forwarded to ``func``.

        Returns:
            The value ``func`` returns.

        """
        self._require_open("run work in")
        return await asyncify(func, *args, **kwargs)

    async def _reserve_threads(
        self, demand: int, output: OutputName, borrower: object
    ) -> _Reservation:
        """
        Reserves every node thread a run may hold at once before it reads anything.

        A run nested inside another run on the same event loop (e.g. as a stored
        workflow) holds its threads in the parent run's borrower. The child run borrows
        its threads from the parent run's reservation when it has enough. It never waits
        there for them.

        Otherwise, it takes threads from the event loop's budget. There it waits while
        other borrowers hold them. Each event loop has its own budget. A synchronous run
        inside a sync-only module runs on an event loop of its own, so it never borrows
        from or waits on the enclosing run's threads.

        Args:
            demand: The max number of node threads the run may hold at once.
            output: The name of the workflow output being run.
            borrower: What holds the threads: the task that starts the run/execution.

        Returns:
            The run's reservation. It is released when its output stream closes or the
            execution shuts down.

        Raises:
            InvalidPipelineError: If ``demand`` exceeds the event loop's node-thread
                budget, or what the borrower's open output streams leave free.

        """
        budget, outer = _resolve_thread_budget(), _enclosing.get()

        if outer is None or outer.loop_budget is not budget:
            enclosing, _borrower = None, borrower
        else:
            enclosing, _borrower = outer, outer.borrower

        held, total = budget.borrowed_tokens[_borrower], budget.total_tokens
        kind = "an async" if self.is_async else "a synchronous"

        if enclosing is not None and demand <= enclosing.lendable.available_tokens:
            lender = enclosing.lendable
        elif demand > total:
            msg = (
                f"workflow output {output!r} may hold {demand} threads at once for "
                f"modules without {kind} implementation. The node-thread budget is "
                f"{total}. Raise RIKO_NODE_THREADS, or shorten the chain of such "
                "modules."
            )
            raise InvalidPipelineError(msg)
        elif held + demand > total and enclosing is None:
            msg = (
                f"workflow output {output!r} may hold {demand} threads at once for "
                f"modules without {kind} implementation. The caller's open output "
                f"streams already hold {held} of the node-thread budget of {total}. "
                "Close them first, or raise RIKO_NODE_THREADS."
            )
            raise InvalidPipelineError(msg)
        elif held + demand > total:
            msg = (
                f"workflow output {output!r} runs inside another run, for example as a "
                f"nested stored workflow. It may hold {demand} threads at once, but "
                f"its parent's open output streams already hold {held} of the "
                f"node-thread budget of {total}. It cannot wait for threads its parent "
                "holds, so raise RIKO_NODE_THREADS."
            )
            raise InvalidPipelineError(msg)
        else:
            lender = budget

        reservation = await lender.acquire_on_behalf_of(demand, _borrower, budget)

        if demand:
            try:
                self.enter_context(reservation)
            except BaseException:
                reservation.release()
                raise

        return reservation

    async def _run_on_node_thread[R, **P](
        self,
        runner: async_runner,
        func: Callable[P, R | Awaitable[R]],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Runs a node's blocking step on one of the run's node threads."""
        self._require_open("run work in")
        return await runner(func, *args, **kwargs)

    def _worker(self, limiter: CapacityLimiter | None = None) -> WorkerCall:
        return partial(self._run_on_node_thread, asyncify.using(limiter=limiter))

    def _build_extras[V](
        self,
        node: PreparedNode | PreparedSplitter,
        inputs: NodeInputs[V],
        values: Values | None,
        to_sync: Drain[object],
    ) -> ExecutionExtras[V]:
        """
        Builds the keyword arguments the execution adds to a node's call.

        Selects a loop node's embed for the mode its host pipe runs in.

        Args:
            node: The prepared node or splitter being built.
            inputs: The streams wired onto the node's input ports.
            values: The values acquired for the node's bindings, keyed by slot.
            to_sync: Pulls an async-only embed's output stream under a sync host.

        Returns:
            A record containing the node's positional input streams, its acquired values
            as a resource view, its host's embed, and a splitter's limits and read host.

        """
        module = node.module

        if isinstance(node, PreparedSplitter) or node.embed is None:
            embed = None
        else:
            is_async = self.is_async and module.async_pipe is not None

            embed = select_embed(
                node.embed,
                host_is_async=is_async or module.sync_pipe is None,
                run_sync=self.run_sync,
                to_sync=to_sync,
            )

        takes_tee = module.takes_tee

        return ExecutionExtras(
            others=inputs.others,
            resources=None if values is None else ResourceView(values),
            embed=embed,
            tee_limits=self.settings.tee_limits if takes_tee else None,
            tee_start_soon=self._tee_start_soon if takes_tee else None,
            tee_on_failure=self._record_failure if takes_tee else None,
        )

    @overload
    def enter_context(
        self, cm: AbstractContextManager[BlockingPortal]
    ) -> BlockingPortal: ...
    @overload
    def enter_context[V](self, cm: AbstractContextManager[V]) -> V: ...
    def enter_context[V](
        self, cm: AbstractContextManager[BlockingPortal | V]
    ) -> BlockingPortal | V:
        """
        Enters a synchronous ``cm`` on the execution exit stack.

        When ``cm`` only wraps an early close in an error group, the context managers
        entered before it still see the original close. Use ``enter_async_context`` for
        a context manager that holds an async cancel scope or task group.

        Args:
            cm: A synchronous context manager that exits when the execution exits.

        Returns:
            The value ``cm`` yields on entry.

        """
        self._require_open("add a resource to")
        return self._stack.enter_context(PassingGeneratorExit(cm))

    def _require_bindings(
        self, binding: Mapping[str, ResourceName]
    ) -> dict[str, Resource[object]]:
        """Requires the context to provide every resource a node binds, by slot."""
        context = self.context
        available = {} if context is None else context.resources

        if missing := sorted(set(binding.values()).difference(available)):
            names = ", ".join(map(repr, missing))
            msg = f"the context doesn't provide resource(s) {names}"
            raise InvalidPipelineError(msg)

        return map_values(available.__getitem__, binding)

    def _resolve_node_inputs[V](
        self,
        steps: Mapping[PortKey, list[V]],
        incoming: FrozenWorkflowEdges,
        seed: V | None,
    ) -> NodeInputs[V]:
        """
        Routes upstream port outputs into a node's input ports.

        The default input port receives the input stream. ``seed`` supplies it only when
        no edge targets that port. Edges into named ``in:<name>`` ports become the named
        streams, and are keyed by their name. Edges into positional ``in:<n>`` ports
        become the positional streams, and are ordered by ``n``.

        Args:
            steps: The streams each upstream port has left to hand out.
            incoming: The stream edges that target the node.
            seed: The items fed to the node's open input, if any.

        Returns:
            The node's input stream (``None`` when neither an edge nor ``seed`` fills
            the default port), its named streams, and its positional streams.

        """
        stream = seed
        indexed: list[tuple[int, V]] = []
        named: dict[PortName, V] = {}

        for edge in incoming:
            input_port = parse_port(edge.target_port)
            output_stream = steps[edge.source_key].pop()

            if input_port.is_default:
                stream = output_stream
            elif input_port.index is not None:
                indexed.append((input_port.index, output_stream))
            elif input_port.name is not None:
                named[input_port.name] = output_stream

        ordered = sorted(indexed, key=lambda item: item[0])
        others = [_stream for _, _stream in ordered] if ordered else None
        return NodeInputs(stream, named, others)
