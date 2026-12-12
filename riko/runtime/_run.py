# vim: sw=4:ts=4:expandtab
"""Runs a pipeline definition in a fresh one-shot sync or async execution."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, contextmanager
from enum import Enum, auto
from typing import TYPE_CHECKING, Never, Self

from attrs import define, field

from riko.bado._aiterutils import maybe_aclosing
from riko.base._exceptions import PipelineStateError, get_exc_info
from riko.base._iterutils import maybe_closing, warn_unclosed
from riko.execution._async_execution import (
    AsyncExecution,
    _aclosing_unopened_seed,  # pyright: ignore[reportPrivateUsage]
)
from riko.execution._execution import closing_unread_seed
from riko.execution._prepared import ExecutionPlan
from riko.execution._sync_execution import (
    SyncExecution,
    _closing_unopened_seed,  # pyright: ignore[reportPrivateUsage]
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator
    from types import NotImplementedType

    from riko.definitions._pipeline_definition import PipelineDefinition
    from riko.types._streams import AsyncStreamOf, InputLike, StreamOf
    from riko.types._wrappers import Dispatcher

_SUBJ = "pipeline run"


class _RunState(Enum):
    """The states of a pipeline stream's run."""

    PENDING = auto()
    OPEN = auto()
    READING = auto()
    CLOSED = auto()


@contextmanager
def _open_run[T](
    definition: PipelineDefinition[T], dispatcher: Dispatcher, seed: InputLike | None
) -> Generator[StreamOf[T]]:
    """Sync executes a definition and yields the stream it runs."""
    with _closing_unopened_seed(seed):
        plan = ExecutionPlan.from_workflow(definition.workflow, dispatcher)

    with SyncExecution(definition.context, settings=definition.settings) as execution:
        stream = execution.run(plan, seed=seed)

        with maybe_closing(stream):
            yield stream


@asynccontextmanager
async def _aopen_run[T](
    definition: PipelineDefinition[T], dispatcher: Dispatcher, seed: InputLike | None
) -> AsyncGenerator[AsyncStreamOf[T]]:
    """Async executes a definition and yields the stream it runs."""
    async with _aclosing_unopened_seed(seed):
        plan = ExecutionPlan.from_workflow(definition.workflow, dispatcher)

    execution = AsyncExecution(definition.context, settings=definition.settings)

    async with execution:
        stream = await execution.arun(plan, seed=seed)

        async with maybe_aclosing(stream):
            yield stream


def run_pipeline[T](
    definition: PipelineDefinition[T],
    dispatcher: Dispatcher,
    *,
    seed: InputLike | None = None,
) -> Generator[T, None]:
    """
    Synchronously runs a pipeline definition in a fresh one-shot execution.

    The execution closes the run's resources when the returned iterator ends or is
    closed.

    Args:
        definition: The pipeline definition to run, with its context and settings.

        dispatcher: Finds each node's pipe by name, whether a module such as ``fetch``
            or a stored workflow's ``pipe_<id>``.

    Keyword Args:
        seed: Items for the definition's open input: one item, an item stream, an async
            item stream, or an awaitable resolving to one of those. Omit it when the
            definition is self-starting (default: None).

    Yields:
        The items the definition produces.

    Raises:
        InvalidPipelineError: If the definition's workflow cannot be planned, a declared
            input is missing or invalid, or no ``seed`` is given and the definition is
            not self-starting. Closes a seed the run never took.

    Examples:
        >>> from riko.definitions._pipeline_definition import PipelineDefinition
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> definition = PipelineDefinition.from_module("count")
        >>> list(run_pipeline(definition, dispatcher, seed=[{"x": 1}]))
        [{'count': 1}]

    """
    with _open_run(definition, dispatcher, seed) as stream:
        yield from stream


async def arun_pipeline[T](
    definition: PipelineDefinition[T],
    dispatcher: Dispatcher,
    *,
    seed: InputLike | None = None,
) -> AsyncGenerator[T, None]:
    """
    Asynchronously runs a pipeline definition in a fresh one-shot execution.

    The execution closes the run's resources when the returned async iterator ends or
    is closed. Closing an abandoned iterator closes its stream before the execution
    exits.

    Args:
        definition: The pipeline definition to run, with its context and settings.

        dispatcher: Finds each node's pipe by name, whether a module such as ``fetch``
            or a stored workflow's ``pipe_<id>``.

    Keyword Args:
        seed: Items for the definition's open input: one item, an item stream, an async
            item stream, or an awaitable resolving to one of those. Omit it when the
            definition is self-starting (default: None).

    Yields:
        The items the definition produces.

    Raises:
        InvalidPipelineError: If the definition's workflow cannot be planned, a declared
            input is missing or invalid, or no ``seed`` is given and the definition is
            not self-starting. Closes a seed the run never took.

    Examples:
        >>> from riko import alist, run
        >>> from riko.definitions._pipeline_definition import PipelineDefinition
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> definition = PipelineDefinition.from_module("count")
        >>>
        >>> seed = [{"x": 1}]
        >>> run(alist, arun_pipeline(definition, dispatcher, seed=seed))
        [{'count': 1}]

    """
    async with _aopen_run(definition, dispatcher, seed) as stream:
        async for item in stream:
            yield item


@define(eq=False)
class _PipelineStream[T]:
    """
    One single-use pipeline run that can be iterated with ``for`` or ``async for``.

    The stream is its own (a)sync iterator: once consumed or closed, another ``for``
    loop yields nothing and ``next(stream, default)`` returns ``default``. A stream that
    started but was neither consumed nor closed warns during garbage collection.

    Attributes:
        definition: The pipeline definition to run.
        dispatcher: Finds each node's pipe by name.
        seed: Items for the definition's open input.

    Examples:
        >>> from riko.definitions._pipeline_definition import PipelineDefinition
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> definition = PipelineDefinition.from_module("count")
        >>> list(_PipelineStream(definition, dispatcher, [{"x": 1}]))
        [{'count': 1}]

    """

    definition: PipelineDefinition[T]
    dispatcher: Dispatcher
    seed: InputLike | None = None
    _stack: ExitStack | AsyncExitStack | None = field(default=None, init=False)
    _stream: StreamOf[T] | AsyncStreamOf[T] | None = field(default=None, init=False)
    _state: _RunState = field(default=_RunState.PENDING, init=False)

    def _require_sync(self) -> ExitStack:
        if isinstance(self._stack, AsyncExitStack):
            action = "synchronously iterate"
            raise PipelineStateError("asynchronous", action, subject=_SUBJ)
        elif self._stack is None:
            self._stack = ExitStack()

        return self._stack

    def _require_async(self) -> AsyncExitStack:
        if isinstance(self._stack, ExitStack):
            action = "asynchronously iterate"
            raise PipelineStateError("synchronous", action, subject=_SUBJ)
        elif self._stack is None:
            self._stack = AsyncExitStack()

        return self._stack

    def start(self) -> Self:
        """
        Synchronously starts the execution with its seed.

        Starting again does nothing.

        Returns:
            This stream.

        Raises:
            PipelineStateError: If the stream is iterated asynchronously.
            InvalidPipelineError: If the workflow cannot be planned or has an invalid
                seed.

        """
        stack = self._require_sync()

        if self._state is _RunState.PENDING:
            self._state = _RunState.READING
            run = _open_run(self.definition, self.dispatcher, self.seed)

            try:
                self._stream = stack.enter_context(run)
            except BaseException:
                self._state = _RunState.CLOSED
                raise

            self._state = _RunState.OPEN

        return self

    async def astart(self) -> Self:
        """
        Asynchronously starts the execution with its seed.

        Starting again does nothing.

        Returns:
            This stream.

        Raises:
            PipelineStateError: If the stream is iterated synchronously.
            InvalidPipelineError: If the workflow cannot be planned or has an invalid
                seed.

        """
        stack = self._require_async()

        if self._state is _RunState.PENDING:
            self._state = _RunState.READING
            run = _aopen_run(self.definition, self.dispatcher, self.seed)

            try:
                self._stream = await stack.enter_async_context(run)
            except BaseException:
                self._state = _RunState.CLOSED
                raise

            self._state = _RunState.OPEN

        return self

    def __or__(self, other: object) -> NotImplementedType:
        """
        Refuses a module name after a stream.

        ``items | pipeline | "sort"`` groups as ``(items | pipeline) | "sort"``. This
        chains ``"sort"`` onto a stream, not the pipeline. Use
        ``items | (pipeline | "sort")`` instead. A pipeline after a stream
        (``items | pipeline | other``), however, is valid.

        Args:
            other: The value on the right of ``|``.

        Returns:
            ``NotImplemented`` so a pipeline on the right takes the stream as its seed.

        Raises:
            TypeError: If ``other`` is a module name, with a hint to compose first.

        Examples:
            >>> from riko.definitions._pipeline_definition import PipelineDefinition
            >>> from riko.runtime._resolver import dispatcher
            >>>
            >>> definition = PipelineDefinition.from_module("count")
            >>> stream = _PipelineStream(definition, dispatcher, [])
            >>> stream | "sort"
            Traceback (most recent call last):
            TypeError: compose the pipeline first: items | (pipeline | 'sort')

        """
        if isinstance(other, str):
            msg = f"compose the pipeline first: items | (pipeline | {other!r})"
            raise TypeError(msg)

        return NotImplemented

    def __iter__(self) -> Self:
        """
        Starts synchronous iteration.

        Returns:
            This stream.

        Raises:
            PipelineStateError: If the stream is iterated asynchronously.

        """
        if self._state is not _RunState.CLOSED:
            self._require_sync()

        return self

    def __next__(self) -> T:
        """
        Synchronously reads the run's next item.

        Returns:
            The pipeline's next item.

        Raises:
            StopIteration: When the run is consumed or closed, and on every later call.
            PipelineStateError: If the stream is iterated asynchronously, or another
                read or start is in progress.

        """
        if self._state is _RunState.CLOSED:
            raise StopIteration

        stack = self._require_sync()
        stream = self.start()._stream

        if self._state is _RunState.READING or not isinstance(stream, Iterator):
            raise PipelineStateError("reading", "read", subject=_SUBJ)

        self._state = _RunState.READING

        try:
            item = next(stream)
        except StopIteration:
            self._state = _RunState.CLOSED
            stack.close()
            raise
        except BaseException as error:
            self._state = _RunState.CLOSED

            if stack.__exit__(*get_exc_info(error)):
                raise StopIteration from None

            raise

        self._state = _RunState.OPEN
        return item

    def __exit__(self, kind: object, error: BaseException | None, *_: object) -> bool:
        """
        Closes the run and exits its execution with the block's error.

        Returns:
            Whether the execution suppressed the block's error.

        """
        stack, state, suppressed = self._stack, self._state, False
        given, error = error, GeneratorExit() if error is None else error

        if isinstance(stack, AsyncExitStack) and state is not _RunState.CLOSED:
            action = "synchronously close"
            raise PipelineStateError("asynchronous", action, subject=_SUBJ)
        elif state is _RunState.READING:
            raise PipelineStateError("reading", "close", subject=_SUBJ)

        try:
            if isinstance(stack, ExitStack):
                suppressed = bool(stack.__exit__(*get_exc_info(error)))
        finally:
            self._state = _RunState.CLOSED

        if state is _RunState.PENDING:
            with closing_unread_seed(self.seed):
                pass

        return given is not None and suppressed

    def close(self) -> None:
        """
        Stops the run and releases its resources (closing again does nothing).

        Raises:
            PipelineStateError: If the stream is being iterated asynchronously (use
                ``aclose`` instead), or a read or start is in progress.

        """
        self.__exit__(None, None, None)

    def __aiter__(self) -> Self:
        """
        Starts asynchronous iteration.

        Returns:
            This stream.

        Raises:
            PipelineStateError: If the stream is iterated synchronously.

        """
        if self._state is not _RunState.CLOSED:
            self._require_async()

        return self

    async def __anext__(self) -> T:
        """
        Asynchronously reads the run's next item.

        Returns:
            The pipeline's next item.

        Raises:
            StopAsyncIteration: When the run is consumed or closed, and on every later
                call.

            PipelineStateError: If the stream is iterated synchronously, or another read
                or start is in progress.

        """
        if self._state is _RunState.CLOSED:
            raise StopAsyncIteration

        stack = self._require_async()
        stream = (await self.astart())._stream

        if self._state is _RunState.READING or not isinstance(stream, AsyncIterator):
            raise PipelineStateError("reading", "read", subject=_SUBJ)

        self._state = _RunState.READING

        try:
            item = await anext(stream)
        except StopAsyncIteration:
            self._state = _RunState.CLOSED
            await stack.aclose()
            raise
        except BaseException as error:
            self._state = _RunState.CLOSED

            if await stack.__aexit__(*get_exc_info(error)):
                raise StopAsyncIteration from None

            raise

        self._state = _RunState.OPEN
        return item

    async def __aexit__(
        self, kind: object, error: BaseException | None, *_: object
    ) -> bool:
        """
        Closes the run and exits its execution with the block's error.

        Returns:
            Whether the execution suppressed the block's error.

        """
        stack, state, suppressed = self._stack, self._state, False
        given, error = error, GeneratorExit() if error is None else error
        exc_info = get_exc_info(error)

        if state is _RunState.READING:
            raise PipelineStateError("reading", "close", subject=_SUBJ)

        try:
            if isinstance(stack, AsyncExitStack):
                suppressed = bool(await stack.__aexit__(*exc_info))
            elif isinstance(stack, ExitStack):
                suppressed = bool(stack.__exit__(*exc_info))
        finally:
            self._state = _RunState.CLOSED

        if state is _RunState.PENDING:
            async with closing_unread_seed(self.seed, is_async=True):
                pass

        return given is not None and suppressed

    async def aclose(self) -> None:
        """
        Stops the run and releases its resources (closing again does nothing).

        Raises:
            PipelineStateError: If a read or start is in progress.

        """
        await self.__aexit__(None, None, None)

    def __enter__(self) -> Never:
        """
        Refuses ``with`` since a stream is not a context manager.

        Raises:
            TypeError: Always. ``pipeline.open(items)`` returns a context manager.

        """
        msg = "a pipeline stream is not a context manager. "
        raise TypeError(msg + "Use `with pipeline.open(items)`, which returns one")

    async def __aenter__(self) -> Never:
        """
        Refuses ``async with`` since a stream is not an async context manager.

        Raises:
            TypeError: Always. ``pipeline.open(items)`` returns a context manager.

        """
        msg = "a pipeline stream is not an async context manager. Use "
        raise TypeError(msg + "`async with pipeline.open(items)`, which returns one")

    def __del__(self) -> None:
        """Warns when a started run is garbage collected before it finishes."""
        try:
            if getattr(self, "_state", None) in (_RunState.OPEN, _RunState.READING):
                msg = f"unclosed {_SUBJ}. Iterate it to the end, close it, or iterate"
                warn_unclosed(self, msg + " it inside `with pipeline.open(items)`.")
        except (TypeError, AttributeError):  # globals are None at exit
            pass


@define(eq=False)
class _PipelineRun[T]:
    """
    A context manager over one pipeline run that closes the run on exit.

    ``with`` yields a synchronous iterator and ``async with`` an asynchronous one.
    Entering the block starts the run. Its execution takes the seed before the first
    read. Leaving the block closes the run in the task that opened it.

    Attributes:
        stream: The run's stream.

    Examples:
        >>> from riko.definitions._pipeline_definition import PipelineDefinition
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> definition = PipelineDefinition.from_module("count")
        >>> stream = _PipelineStream(definition, dispatcher, [{"x": 1}])
        >>>
        >>> with _PipelineRun(stream) as items:
        ...     print(next(items))
        {'count': 1}

    """

    stream: _PipelineStream[T]

    def __enter__(self) -> Iterator[T]:
        """
        Starts the run synchronously.

        Returns:
            An iterator over the pipeline's items.

        Raises:
            InvalidPipelineError: If the workflow cannot be planned or has an invalid
                seed.

        """
        return self.stream.start()

    def __exit__(self, kind: object, error: BaseException | None, *_: object) -> bool:
        """Closes the run with the block's error."""
        return self.stream.__exit__(kind, error)

    async def __aenter__(self) -> AsyncStreamOf[T]:
        """
        Starts the run asynchronously.

        Returns:
            An async iterator over the pipeline's items.

        Raises:
            InvalidPipelineError: If the workflow cannot be planned or has an invalid
                seed.

        """
        return await self.stream.astart()

    async def __aexit__(
        self, kind: object, error: BaseException | None, *_: object
    ) -> bool:
        """Closes the run with the block's error."""
        return await self.stream.__aexit__(kind, error)


__all__ = ["arun_pipeline", "run_pipeline"]
