# vim: sw=4:ts=4:expandtab
"""
Limits a stream by elapsed time.

The sync pipe yields items as they arrive. The async pipe collects items until the
deadline before yielding them, so either pipe can bound an unbounded input stream.

Examples:
    Basic usage::

        >>> from itertools import count
        >>> from time import sleep
        >>> from riko.modules.timeout import pipe
        >>>
        >>> def gen_stream():
        ...     for x in count():
        ...         sleep(0.1)
        ...         yield {"x": x}
        >>>
        >>> len(list(pipe(gen_stream(), conf={"milliseconds": "290"})))
        2

Attributes:
    OPTS: Operator decoration options.
    DEFAULTS: Default operator configuration.

"""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator, Iterable, Iterator
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Self

from riko.bado._aiterutils import as_async
from riko.bado.itertools import materialize
from riko.base._dateutils import Deadline
from riko.base._logging import get_logger
from riko.types._enums import BasicCastType

from ._decorators import operator

if TYPE_CHECKING:
    from logging import Logger

    from riko.coercion._configs import TimeoutObjconf
    from riko.types._options import DecorationOptions, Defaults
    from riko.types._streams import AnyIterable, Feed, Stream
    from riko.types._wrappers import PipeTuples

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = {"ptype": BasicCastType.INT}
DEFAULTS: Defaults = {}
MS_PER_SECOND = 1_000


class AsyncTimeoutIterator[T](AsyncIterator[T]):
    """
    Iterates a stream asynchronously until a deadline passes.

    The deadline starts at the first item and is checked between items. Awaiting the
    iterator collects the items that arrive before the deadline.

    Args:
        elements: The sync or async stream to bound.

    Keyword Args:
        timeout_ms: Milliseconds to keep iterating; 0 or less never times out.

    Examples:
        >>> from riko.bado import alist, run
        >>>
        >>> run(alist, AsyncTimeoutIterator(range(3), timeout_ms=1000))
        [0, 1, 2]

    """

    aiter: AsyncIterator[T]
    timeout: float

    def __init__(self, elements: AnyIterable[T], timeout_ms: int = 0) -> None:
        self.aiter = as_async(elements, cooperative=True)
        self.timeout = max(timeout_ms, 0) / MS_PER_SECOND
        self.deadline: Deadline | None = None

    async def _collect(self) -> Iterator[T]:
        return await materialize(self)

    def _raise_if_expired(self) -> None:
        if self.timeout:
            if self.deadline is None:
                self.deadline = Deadline.from_timeout(self.timeout)
            elif self.deadline.expired:
                raise StopAsyncIteration

    def __await__(self) -> Generator[None, None, Iterator[T]]:
        return self._collect().__await__()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        self._raise_if_expired()
        item = await anext(self.aiter)
        self._raise_if_expired()
        return item


class TimeoutIterator[T](Iterator[T]):
    """
    Iterates a stream until a deadline passes.

    The deadline starts at the first item and is checked between items.

    Args:
        elements: The stream to bound.

    Keyword Args:
        timeout_ms: Milliseconds to keep iterating; 0 or less never times out.

    Examples:
        >>> list(TimeoutIterator(range(3), timeout_ms=1000))
        [0, 1, 2]

    """

    timeout: float

    def __init__(self, elements: Iterable[T], timeout_ms: int = 0) -> None:
        self.iter: Iterator[T] = iter(elements)
        self.timeout = max(timeout_ms, 0) / MS_PER_SECOND
        self.deadline: Deadline | None = None

    def _raise_if_expired(self) -> None:
        if self.timeout:
            if self.deadline is None:
                self.deadline = Deadline.from_timeout(self.timeout)
            elif self.deadline.expired:
                raise StopIteration

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> T:
        self._raise_if_expired()
        item = next(self.iter)
        self._raise_if_expired()
        return item


async def async_parser(
    stream: Feed, objconf: TimeoutObjconf, tuples: PipeTuples, **kwargs: object
) -> Stream:
    """
    Asynchronously collects items until the configured duration elapses.

    Args:
        stream: The input stream. Note: this shares the `tuples` iterator, so consuming
            it consumes `tuples` as well.

        objconf: The module configuration: any ``timedelta`` unit.

        tuples: Iterable of tuples of (item, objconf): `item` is an element in the
            input stream and `objconf` is the item configuration. Note: this shares
            the `stream` iterator, so consuming it consumes `stream` as well.

    Returns:
        A sync iterator over the items collected before the deadline. Awaiting
        collects items until the timeout expires or the source ends. So an
        unbounded ``Feed`` is bounded by the deadline, and every collected item
        is held in memory. A total of 0 means no timeout.

    Examples:
        >>> from itertools import count
        >>> from riko import async_sleep, run
        >>> from meza.fntools import Objectify
        >>>
        >>> objconf = Objectify({"milliseconds": 290})
        >>>
        >>> async def paginated_api():
        ...     # Paginated API — collect items until timeout:
        ...     for page in count():
        ...         await async_sleep(0.1)
        ...         yield {"page": page, "data": f"result_{page}"}
        >>>
        >>> api = paginated_api()
        >>> len(list(run(async_parser, api, objconf, iter(()))))
        2

    """
    # objconf only parses on __getitem__
    td_kwargs: dict[str, int] = {k: objconf[k] for k in objconf if k}
    time_ms = timedelta(**td_kwargs) // timedelta(milliseconds=1)
    return await AsyncTimeoutIterator(stream, time_ms)


def parser(
    stream: Stream, objconf: TimeoutObjconf, tuples: PipeTuples, **kwargs: object
) -> Stream:
    """
    Streams items until the configured duration elapses.

    Args:
        stream: The input stream. Note: this shares the `tuples` iterator, so consuming
            it consumes `tuples` as well.

        objconf: The module configuration: any ``timedelta`` unit.

        tuples: Iterable of tuples of (item, objconf): `item` is an element in the
            input stream and `objconf` is the item configuration. Note: this shares
            the `stream` iterator, so consuming it consumes `stream` as well.

    Returns:
        A lazy iterator that stops once the deadline passes. A total of 0 means
        no timeout.

    Examples:
        >>> from time import sleep
        >>> from meza.fntools import Objectify
        >>> from itertools import count
        >>>
        >>> objconf = Objectify({"milliseconds": 290})
        >>>
        >>> def gen_stream():
        ...     for x in count():
        ...         sleep(0.1)
        ...         yield {"x": x}
        >>>
        >>> len(list(parser(gen_stream(), objconf, iter(()))))
        2

    """
    # objconf only parses on __getitem__
    td_kwargs: dict[str, int] = {k: objconf[k] for k in objconf if k}
    time_ms = timedelta(**td_kwargs) // timedelta(milliseconds=1)
    return TimeoutIterator(stream, time_ms)


@operator(DEFAULTS, is_async=True, **OPTS)
async def async_pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Streams items until the timeout expires.

    Not lazy: awaiting collects items until the timeout expires and holds every
    collected item in memory. Accepts either a sync stream or an async ``Feed``
    (e.g. an async generator); an unbounded ``Feed`` is bounded by the deadline.
    Units are additive, so ``seconds`` and ``milliseconds`` together give their
    sum.

    Args:
        items (Feed): The input stream.

        conf (dict): The module configuration. Each key is cast to an int, so a
            numeric string is accepted. A total of 0 means no timeout and the
            whole source is returned.

            days (int): Days to wait (default: 0).
            seconds (int): Seconds to wait (default: 0).
            microseconds (int): Microseconds to wait (default: 0).
            milliseconds (int): Milliseconds to wait (default: 0).
            minutes (int): Minutes to wait (default: 0).
            hours (int): Hours to wait (default: 0).
            weeks (int): Weeks to wait (default: 0).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each item is nested under. Ignored when ``emit`` is True
            (default: "timeout").

        emit (bool): Whether to emit each item directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Examples:
        >>> from itertools import count
        >>> from riko import alist, async_sleep, run
        >>>
        >>> async def paginated_api():
        ...     for page in count():
        ...         await async_sleep(0.1)
        ...         yield {"page": page}
        >>>
        >>> conf = {"milliseconds": 290}
        >>> stream = async_pipe(paginated_api(), conf=conf)
        >>> len(run(alist, stream))
        2

    """
    return await async_parser(*args, **kwargs)


@operator(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Streams items from a stream until a certain amount of time has passed.

    Lazy: items pass through as they arrive and the source is abandoned once the
    deadline is reached. Units are additive, so ``seconds`` and ``milliseconds``
    together give their sum.

    Args:
        items (Items): The input stream.

        conf (dict): The module configuration. Each key is cast to an int, so a
            numeric string is accepted. A total of 0 means no timeout and the
            whole source is returned.

            days (int): Days to wait (default: 0).
            seconds (int): Seconds to wait (default: 0).
            microseconds (int): Microseconds to wait (default: 0).
            milliseconds (int): Milliseconds to wait (default: 0).
            minutes (int): Minutes to wait (default: 0).
            hours (int): Hours to wait (default: 0).
            weeks (int): Weeks to wait (default: 0).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each item is nested under. Ignored when ``emit`` is True
            (default: "timeout").

        emit (bool): Whether to emit each item directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Examples:
        >>> from itertools import count
        >>> from time import sleep
        >>>
        >>> def gen_stream():
        ...     for x in count():
        ...         sleep(0.1)
        ...         yield {"x": x}
        >>>
        >>> len(list(pipe(gen_stream(), conf={"milliseconds": "290"})))
        2
        >>> next(pipe(gen_stream(), conf={"milliseconds": "290"}, emit=False))
        {'timeout': {'x': 0}}

    """
    return parser(*args, **kwargs)
