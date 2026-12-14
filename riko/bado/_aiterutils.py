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

Attributes:
    aclose_owner: Takes over an execution's close: starts the close in a separate task
        that catches a close's failure, and returns at once. The execution then raises
        the failure (if any) on exit.

        An ``aauto_close`` reads ``aclose_owner`` when created, then hands over any sync
        close that a cancelled ``aclose`` can't start. Without an ``aclose_owner``, that
        resource stays open until garbage collected. If ``aclose_owner`` refuses the
        close by raising (e.g., because the execution has ended), the close is skipped
        and ``aclose`` raises the refusal.

        An ``AsyncTee`` without ``start_soon`` reads ``aclose_owner`` when created. If
        the tee closes while a branch is reading the tee's source, the tee hands over
        the source's close once that read ends. Without an ``aclose_owner``, the tee
        closes the source itself and only logs a failure. If ``aclose_owner`` refuses
        the close, the tee logs the refusal and closes the source itself.

"""

from __future__ import annotations

from collections.abc import AsyncIterable
from contextvars import ContextVar
from functools import partial
from itertools import chain
from types import AsyncGeneratorType, GeneratorType
from typing import TYPE_CHECKING, Self

from riko.base._guards import is_async_callable
from riko.base._iterutils import (
    auto_close,
    gen_non_null,
    has_open_resource,
    raise_failures,
    unique_everseen,
    warn_unclosed,
)
from riko.types._io import resolve_closer

from ._backend import async_sleep, get_cancelled_exc_class, is_cancel_requested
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

type ACloseOwner = Callable[[Callable[[], Awaitable[object]]], None]

aclose_owner: ContextVar[ACloseOwner | None] = ContextVar("aclose_owner", default=None)


async def _gen_paced[T](stream: Iterator[T], cooperative: bool) -> AsyncGenerator[T]:
    """Streams a sync iterator's items and optionally pauses between yields."""
    for item in stream:
        if cooperative:
            await async_sleep(0)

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
        cooperative: Yield control before item so concurrent tasks (e.g., a timeout) can
            run (default: False).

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
        cooperative: Yield control before each sync ``source`` item so concurrent tasks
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

    Use ``async_merge`` instead to drain concurrently when each batch is itself an async
    iterable.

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
    *,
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

    The async twin of ``auto_close``. Closes each closable on exhaustion, an early
    close, or an exception. Also closes the source when it is closable. An ``aclose``
    before the first read releases everything. Skips values with no close (including
    ``None``). A closed wrapper is exhausted, as a closed async generator is.

    Use ``maybe_aclosing`` instead when the handle is consumed inside one ``async with``
    block. This wrapper is for a handle whose consumption is deferred.

    E.g., a parser that returns a lazy iterator over an open file keeps the file alive
    until the caller drains it. An ``async with`` block would close it before the first
    read. When reading a derived ``source``, e.g., ``fetch.???``, pass the original
    ``fetch`` as ``closables`` so it closes with ``source``.

    Args:
        source: The items to yield.
        closables: The values closed once iteration finishes.

    Keyword Args:
        inline: Whether a sync close runs on the event loop rather than a worker.
            Abandons a worker's close if the caller is cancelled. In that case, the
            worker finishes on its own.

    Warns:
        ResourceWarning: If a wrapper holding a resource (not just generators or other
            wrappers) is read from but garbage collected before it finishes or closes.

    Raises:
        Exception: Whatever a failing close raises, once every closable has been closed.

        ExceptionGroup: If several closes fail. Notes a secondary close failure on the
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
        "_owner",
        "_started",
        "closables",
        "inline",
        "source",
    )

    def __init__(
        self, source: AsyncIterable[T], *closables: object, inline: bool = True
    ) -> None:
        self.source: AsyncIterator[T] = aiter(source)
        owned = unique_everseen((source, *closables), id)
        kept = (value for value in owned if value is not self.source)
        self.closables: tuple[object, ...] = tuple(kept)
        self.inline: bool = inline
        self._open = [True]
        self._started: bool = False
        self._owner: ACloseOwner | None = aclose_owner.get()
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
            await aclose_noting(self.aclose, "closing the stream", primary=primary)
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
        cancellations. Interrupts a close that ``awaits`` before releasing. A sync
        closer meant for a worker thread (``inline`` not set) can't start in a cancelled
        scope. If the wrapper was built inside an execution, that execution runs it
        instead. Otherwise it is skipped.

        Also skips what the execution refuses (e.g., because it has ended), and counts
        it as a failed close. For a graceful close, shield and bound the call yourself,
        i.e., ``with CancelScope(shield=True), move_on_after(timeout):``.

        Raises:
            BaseException: The cancellation that interrupted the closing, with each
                failed close noted on it.

            Exception: Whatever the one failing close raises.
            ExceptionGroup: If several closes fail.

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
            _owner = None if self.inline else self._owner

            for closer in self._closers:
                owner = None if is_async_callable(closer) else _owner

                try:
                    if owner is not None and is_cancel_requested():
                        try:
                            owner(partial(runner, closer))
                        except Exception as failure:  # noqa: BLE001 (raised after the loop)
                            failures.append(failure)
                            await runner(closer)
                    else:
                        await runner(closer)
                except Exception as error:  # noqa: BLE001 (raised after the loop)
                    failures.append(error)
                except BaseException as error:  # noqa: BLE001 (raised after the loop)
                    interrupted = error if interrupted is None else interrupted

        raise_failures("closing the stream", *failures, primary=interrupted)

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
            await aclose_noting(close, "closing the stream", primary=error)


async_chain: _AsyncChain = _AsyncChain()
