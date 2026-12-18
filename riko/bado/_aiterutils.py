# vim: sw=4:ts=4:expandtab
"""
Provides the async stream adapters and close-on-finish wrapper shared across ``bado``.

``async_iter`` and ``as_async`` adapt a sync or async iterable to an async stream,
``async_flatten`` flattens async batches, ``async_chain`` chains iterables,
``aauto_close`` closes open handles once iteration ends, and ``maybe_aclosing`` closes
a closable stream on leaving an ``async with`` block.

Examples:
    Basic usage::

        >>> from io import StringIO
        >>> from riko import alist, as_async, run
        >>> from riko.ext import aauto_close
        >>>
        >>> f = StringIO("hi")
        >>> run(alist, aauto_close(as_async(["a", "b"]), f)), f.closed
        (['a', 'b'], True)

"""

from __future__ import annotations

from collections.abc import AsyncIterable
from functools import partial
from itertools import chain
from time import monotonic
from types import AsyncGeneratorType, GeneratorType
from typing import TYPE_CHECKING, Self

from more_itertools import unique_everseen

from riko.base._config import settings
from riko.base._guards import is_async_callable
from riko.base._iterutils import (
    CLOSE_STREAM_MSG,
    auto_close,
    gen_non_null,
    has_open_resource,
    raise_failures,
    warn_unclosed,
)
from riko.types._io import resolve_closer

from ._backend import checkpoint, get_cancelled_exc_class, is_cancel_requested
from ._util import maybe_async

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Awaitable,
        Callable,
        Iterable,
        Iterator,
    )

    from riko.types._io import Closable
    from riko.types._streams import AnyIterable, AsyncStreamOf

    from ._concurrent import StartSoon


async def _gen_paced[T](stream: Iterator[T], cooperative: bool) -> AsyncGenerator[T]:
    """Converts a sync stream and optionally yields control during long runs."""
    interval = settings.yield_interval
    yielded = monotonic()

    for item in stream:
        if cooperative and monotonic() - yielded >= interval:
            await checkpoint()
            yielded = monotonic()

        yield item


def async_iter[T](source: Iterable[T], cooperative: bool = False) -> aauto_close[T]:
    """
    Converts a sync iterable into an async stream that closes it when iteration ends.

    Use ``as_async`` instead when ``source`` may be either sync or async.

    Closing the stream, even before its first read, also closes the iterator it opened
    from ``source``. E.g., it closes ``source`` itself when ``source`` is an iterator.
    Similar to how closing an :func:`as_async` stream closes its async iterator.

    Args:
        source: The sync iterable to wrap.

    Keyword Args:
        cooperative: Yield control once ``RIKO_YIELD_INTERVAL`` seconds pass without
            yielding so concurrent tasks (e.g., a timeout) can run (default: False).

    Returns:
        An async stream of each item of ``source`` in order.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> run(alist, async_iter(range(3)))
        [0, 1, 2]

    """
    stream = iter(source)
    return aauto_close(_gen_paced(stream, cooperative), stream)


def as_async[T](source: AnyIterable[T], cooperative: bool = False) -> AsyncStreamOf[T]:
    """
    Converts ``source`` to an ``AsyncIterator``.

    Use ``alist`` or ``materialize`` instead to drain ``source`` rather than iterate it.

    Args:
        source: A sync or async iterable.

    Keyword Args:
        cooperative: While reading a sync ``source``, yield control once
            ``RIKO_YIELD_INTERVAL`` seconds pass without yielding so concurrent tasks
            (e.g., a timeout) can run (default: False).

    Returns:
        An async iterator.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> stream = as_async([1, 2])
        >>> run(alist, stream)
        [1, 2]

    """
    if isinstance(source, AsyncIterable):
        result = aiter(source)
    else:
        result = async_iter(source, cooperative=cooperative)

    return result


# anyio.itertools.chain.from_iterable (as of AnyIO 4.16) leaves the iterable it is
# reading open on an early exit, close, or failure. Replace once it closes it.
def async_flatten[T](
    source: AsyncGenerator[Iterable[T], None],
) -> AsyncGenerator[T, None]:
    """
    Flattens async batches into one ordered stream.

    Closes ``source`` and the batch being read when the flattened stream is exhausted,
    closed early, or fails. A concurrent mapper's in-flight calls stop with it.

    Args:
        source: An async generator of batches.

    Returns:
        An async stream of each item of every batch, in batch order.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> async def pairs():
        ...     yield (1, 2)
        ...     yield (3,)
        >>>
        >>> run(alist, async_flatten(pairs()))
        [1, 2, 3]

    """
    return async_chain.from_iterable(source)


# anyio.itertools.chain (as of AnyIO 4.16) closes only its outer iterable on an early
# exit, close, or failure. It leaves the iterable it is reading open until garbage
# collection. Replace once it closes both.
class _AsyncChain:
    """
    Chains sync or async iterables into one async stream.

    The async twin of ``itertools.chain``, with its ``from_iterable`` constructor. Reads
    the outer iterable one element at a time, so it may be endless or async. Closes the
    iterable being read and the outer iterable when the chain is exhausted, closed
    early, or fails. Leaves iterables it never reached open.

    Examples:
        Chain iterables::

            >>> from riko import alist, run
            >>>
            >>> run(alist, async_chain([1, 2], as_async([3])))
            [1, 2, 3]

        Chain the iterables an iterable yields::

            >>> run(alist, async_chain.from_iterable(as_async([[1], [2, 3]])))
            [1, 2, 3]

    """

    def __call__[T](self, *iterables: AnyIterable[T]) -> AsyncGenerator[T]:
        """
        Chains ``iterables`` into one async stream.

        Args:
            iterables: The sync or async iterables to read.

        Returns:
            An async stream of each item of every iterable.

        """
        return self.from_iterable(iterables)

    async def from_iterable[T](
        self, iterables: AnyIterable[AnyIterable[T]]
    ) -> AsyncGenerator[T]:
        """
        Chains the iterables a sync or async iterable yields into one async stream.

        Args:
            iterables: The sync or async iterable of iterables to read.

        Yields:
            Each item of every iterable.

        """
        async with maybe_aclosing(as_async(iterables)) as outer:
            async for iterable in outer:
                async with maybe_aclosing(as_async(iterable)) as stream:
                    async for item in stream:
                        yield item


async def aclose_noting(
    close: Callable[[], Awaitable[object]],
    msg: str,
    primary: BaseException | None = None,
) -> None:
    """
    Closes a resource and raises its failure unless given ``primary`` to note it on.

    The async twin of ``close_noting``. Use this to close after a failed read so the
    read error stays primary. A failure that isn't an ``Exception`` (e.g., a
    cancellation) doesn't count as ``primary`` and always propagates.

    Doesn't shield ``close``. To report failures already caught, use ``raise_failures``
    or ``log_failures``.

    Args:
        close: Closes the resource.
        msg: What ``close`` does.

    Keyword Args:
        primary: The error that stays primary, if any (a cancellation doesn't count).

    Raises:
        Exception: The close failure, when there is no ``primary`` or it is a
            cancellation.

    Examples:
        >>> from functools import partial
        >>> from riko import run
        >>>
        >>> async def close():
        ...     raise OSError("close failed")
        >>>
        >>> error = OSError("read failed")
        >>> run(partial(aclose_noting, close, "closing the stream", primary=error))
        >>> error.__notes__
        ["closing the stream also failed: OSError('close failed')"]
        >>> try:
        ...     run(aclose_noting, close, "closing the stream")
        ... except OSError as failure:
        ...     failure
        OSError('close failed')

    """
    try:
        await close()
    except Exception as failure:  # noqa: BLE001 (raised, or noted on the primary)
        cancelled = isinstance(primary, get_cancelled_exc_class())
        raise_failures(msg, failure, primary=None if cancelled else primary)


class aauto_close[T]:  # noqa: N801
    """
    Passes ``source`` through so it closes ``closables`` when iteration ends.

    The async twin of ``auto_close``. Closes each closable when the source is exhausted,
    closed early, or fails. Also closes the source when it is closable. An ``aclose``
    before the first read releases everything. Skips values with no closer (including
    ``None``). Once closed, this wrapper yields nothing more, like a closed async
    generator.

    Use ``maybe_aclosing`` instead when the handle is consumed inside one ``async with``
    block. This wrapper is for a handle whose consumption is deferred.

    E.g., a parser that returns a lazy iterator over an open file keeps the file alive
    until the caller drains it. An ``async with`` block would close it before the first
    read. When ``source`` reads from another handle, e.g., ``read(f)``, pass ``f`` as
    ``closables`` so it closes with ``source``.

    Args:
        source: The items to yield.
        closables: The values closed once iteration finishes.

    Keyword Args:
        inline: Whether a sync closer runs on the event loop rather than a worker.
            Abandons a worker's closer if the caller is cancelled. In that case, the
            worker finishes on its own.

        start_soon: Starts each task that runs a sync closer a cancelled ``aclose``
            can't run. Default: None, i.e., ``aclose`` skips those closers.

    Warns:
        ResourceWarning: If a wrapper holding a resource (not just generators or other
            wrappers) is read from but garbage collected before it finishes or closes.

    Raises:
        Exception: Whatever a failing closer raises, once every closable is closed.

        ExceptionGroup: If several closers fail. Notes a secondary close failure on the
            primary error, unless it is a cancellation, whose scope discards the note.

    Examples:
        >>> from io import StringIO
        >>> from riko import run
        >>>
        >>> async def read(f):
        ...     yield f.read()
        >>>
        >>> async def drain():
        ...     f = StringIO("hi")
        ...     print([x async for x in aauto_close(read(f), f)], f.closed)
        >>>
        >>> run(drain)
        ['hi'] True

        # Closing before the first read
        >>> async def close_early():
        ...     f = StringIO("hi")
        ...     await aauto_close(read(f), f).aclose()
        ...     print(f.closed)
        >>>
        >>> run(close_early)
        True

    """

    __slots__ = (
        "_closers",
        "_open",
        "_start_soon",
        "_started",
        "closables",
        "inline",
        "source",
    )

    def __init__(
        self,
        source: AsyncIterable[T],
        *closables: object,
        inline: bool = True,
        start_soon: StartSoon | None = None,
    ) -> None:
        self.source: AsyncIterator[T] = aiter(source)
        distinct = unique_everseen((source, *closables), id)
        kept = (value for value in distinct if value is not self.source)
        self.closables: tuple[object, ...] = tuple(kept)
        self.inline: bool = inline
        self._open = [True]
        self._started: bool = False
        self._start_soon = start_soon
        values = chain([self.source], self.closables)
        closers = (resolve_closer(value, is_async=True) for value in values)
        self._closers = tuple(gen_non_null(closers))

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        if not self._open:
            raise StopAsyncIteration

        self._started = True

        try:
            item = await anext(self.source)
        except StopAsyncIteration:
            await self.aclose()
            raise
        except BaseException as primary:
            await aclose_noting(self.aclose, CLOSE_STREAM_MSG, primary=primary)
            raise

        return item

    def __del__(self) -> None:
        """Warns when a started but unclosed wrapper holds a resource."""
        started = getattr(self, "_started", False) and getattr(self, "_open", None)
        values = (getattr(self, "source", None), *getattr(self, "closables", ()))
        ignored = (GeneratorType, AsyncGeneratorType, auto_close, aauto_close)

        try:
            if started and has_open_resource(values, *ignored):
                warn_unclosed(self, "unclosed aauto_close stream. Exhaust or close it.")
        except (TypeError, AttributeError):  # globals are None at exit
            pass

    async def aclose(self) -> None:
        """
        Closes the source and each closable (closing again does nothing).

        Attempts closing even after a cancellation. Then propagates any remaining
        cancellations. Interrupts a closer that ``awaits`` before releasing. A sync
        closer meant for a worker thread (``inline`` not set) can't run in a cancelled
        scope. With ``start_soon``, it runs it in its own task instead. Otherwise,
        it skips it.

        Closes what ``start_soon`` refuses (e.g., because its task group ended) in-place
        instead. Only failed or cancelled closes count as a failure. To close
        gracefully, shield and bound the call yourself. I.e.,
        ``with CancelScope(shield=True), move_on_after(timeout)``.

        Raises:
            BaseException: The cancellation that interrupted the closing, with each
                close failure noted on it.

            Exception: Whatever the one failing closer raises.
            ExceptionGroup: If several closers fail.

        """
        failures: list[Exception] = []
        interrupted: BaseException | None = None

        try:
            # pop is atomic pop and enforces a single close among concurrent callers.
            self._open.pop()
        except IndexError:
            pass
        else:
            runner = maybe_async.using(inline=self.inline, abandon_on_cancel=True)
            start_soon = None if self.inline else self._start_soon

            for closer in self._closers:
                start = None if is_async_callable(closer) else start_soon

                try:
                    if start is not None and is_cancel_requested():
                        try:
                            start(partial(runner, closer))
                        except Exception as failure:  # noqa: BLE001 (raised after the loop)
                            failures.append(failure)
                            await runner(closer)
                            failures.remove(failure)
                    else:
                        await runner(closer)
                except Exception as error:  # noqa: BLE001 (raised after the loop)
                    failures.append(error)
                except BaseException as error:  # noqa: BLE001 (raised after the loop)
                    interrupted = error if interrupted is None else interrupted

        raise_failures(CLOSE_STREAM_MSG, *failures, primary=interrupted)

        if interrupted is not None:
            raise interrupted


class maybe_aclosing[T: Closable | AnyIterable[object]]:  # noqa: N801
    """
    Closes ``stream`` on exit when it has an ``aclose`` or ``close`` method.

    Unlike :func:`contextlib.aclosing`, a stream with no closer (such as a plain async
    iterator) passes through untouched. Callers needn't check first. Entering returns
    ``stream``.

    Args:
        stream: The value to close on exit, such as an async iterator or a file handle.

    Raises:
        Exception: Whatever a failing block raises, with the close failure noted on it.
            The close failure itself, when the block ends without an error or is
            cancelled, since a cancellation's scope would discard the note.

    Examples:
        >>> from riko import run
        >>>
        >>> async def gen():
        ...     yield 1
        ...     yield 2
        >>>
        >>> async def main():
        ...     async with maybe_aclosing(gen()) as stream:
        ...         async for item in stream:
        ...             break
        ...
        ...     print(item, stream.ag_running, stream.ag_frame)
        >>>
        >>> run(main)
        1 False None

    """

    __slots__ = ("stream",)

    def __init__(self, stream: T) -> None:
        self.stream = stream

    async def __aenter__(self) -> T:
        return self.stream

    async def __aexit__(
        self, kind: object, error: BaseException | None, *_: object
    ) -> None:
        if (closer := resolve_closer(self.stream, is_async=True)) is not None:
            close = partial(maybe_async, closer)
            await aclose_noting(close, CLOSE_STREAM_MSG, primary=error)


async_chain: _AsyncChain = _AsyncChain()
