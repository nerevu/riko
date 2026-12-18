"""
Iterable composition, fan-out, interleaving, and pool mapping helpers.

Examples:
    Basic usage::

        >>> from io import StringIO
        >>> from riko.ext import auto_close
        >>>
        >>> f = StringIO("hi")
        >>> stream = auto_close((line.upper() for line in f), f)
        >>> list(stream), f.closed
        (['HI'], True)

"""

from __future__ import annotations

import warnings
from collections import deque
from collections.abc import Collection
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial
from inspect import isawaitable
from itertools import chain, dropwhile, islice, takewhile
from queue import SimpleQueue
from types import GeneratorType
from typing import TYPE_CHECKING, Literal, NoReturn, Self, overload

from ._exceptions import InvalidPipelineError, PipelineError
from ._guards import (
    ASYNC_CLEANUP_MSG,
    ASYNC_CLOSER_MSG,
    get_async_closer,
    get_sync_closer,
    is_known_sequence,
    is_mapping,
    require_sequence,
    require_value,
)
from ._logging import get_logger

if TYPE_CHECKING:
    from collections.abc import (
        Awaitable,
        Callable,
        Generator,
        Iterable,
        Iterator,
        Mapping,
        Sequence,
    )
    from concurrent.futures import Executor, Future
    from contextvars import Context
    from logging import Logger

    from riko.types._io import Closable
    from riko.types._streams import AnyIterable
    from riko.types._wrappers import Func

    from ._config import Limit

logger: Logger = get_logger(__name__)

CLOSE_STREAM_MSG = "closing the stream"


def gen_instances[T](
    items: Iterable[object], accepted: type[T] | tuple[type[T], ...]
) -> Iterator[T]:
    """
    Generates the items that are instances of ``accepted``.

    Args:
        items: The source iterable.
        accepted: The type, or tuple of types, an item must be an instance of.

    Yields:
        Each item that is an instance of ``accepted``.

    Examples:
        >>> list(gen_instances([1, "a", 2.0, None], (int, float)))
        [1, 2.0]

    """
    return (item for item in items if isinstance(item, accepted))


def gen_nested_mappings(value: object) -> Iterator[Mapping[str, object]]:
    """
    Walks a nested value and emits every mapping in it.

    Args:
        value: The value to walk, such as a module configuration.

    Yields:
        Each mapping found, outermost first.

    Examples:
        >>> conf = {"rule": [{"field": "a"}, {"value": {"input": "q"}}]}
        >>> [sorted(found) for found in gen_nested_mappings(conf)]
        [['rule'], ['field'], ['value'], ['input']]

    """
    if is_mapping(value):
        yield value

        for child in value.values():
            yield from gen_nested_mappings(child)
    elif is_known_sequence(value):
        for child in value:
            yield from gen_nested_mappings(child)


@overload
def unique_everseen[T](content: Iterable[T]) -> Iterator[T]: ...
@overload
def unique_everseen[T](
    content: Iterable[T], keyfunc: Callable[[T], object]
) -> Iterator[T]: ...
def unique_everseen[T](
    content: Iterable[T], keyfunc: Callable[[T], object] | None = None
) -> Iterator[T]:
    """
    Deduplicates elements while preserving first-seen order.

    With ``keyfunc``, two elements are duplicates when their stringified keys match;
    without it, when the elements themselves match.

    Args:
        content: The source iterable.

    Keyword Args:
        keyfunc: Optional function producing a uniqueness key per element.

    Yields:
        Each element the first time its key is seen.

    Examples:
        >>> list(unique_everseen("ABBcCaD", str.lower))
        ['A', 'B', 'c', 'D']
        >>> list(unique_everseen([1, 1, 2, 3, 2]))
        [1, 2, 3]

    """
    seen: set[object] = set()

    for element in content:
        key = element if keyfunc is None else str(keyfunc(element))

        if key not in seen:
            seen.add(key)
            yield element


def _get_value(
    item: object, pos: int | None, attr: str | None, msg: Func[str]
) -> object:
    if pos is not None:
        item = require_sequence(item, msg, error=TypeError)[pos]

    if item is not None and attr is not None:
        item = getattr(item, attr)

    return item


def _gen_non_null_positions(
    func: Func[object] | None,
    items: Iterable[object],
    cmp_idx: int,
    arg_idx: int,
    *,
    what: Func[str],
    same: bool,
) -> Iterator[object]:
    """Generates the selected value of each item whose compared position is non-None."""
    for item in items:
        if item is None:
            continue

        seq = require_sequence(item, what, error=TypeError)

        if (cmp := seq[cmp_idx]) is None:
            continue

        arg = cmp if same else seq[arg_idx]
        yield arg if func is None else func(arg)


@overload
def gen_non_null[T, U](
    items: Iterable[tuple[T, U | None] | None],
    func: None = None,
    *,
    cmp_pos: Literal[1],
    arg_pos: Literal[0],
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[T]: ...
@overload
def gen_non_null[T, U, R](
    items: Iterable[tuple[T, U | None] | None],
    func: Callable[[T], R],
    *,
    cmp_pos: Literal[1],
    arg_pos: Literal[0],
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[R]: ...
@overload
def gen_non_null[T](
    items: Iterable[T | None],
    func: None = None,
    *,
    cmp_pos: int | None = None,
    arg_pos: None = None,
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[T]: ...
@overload
def gen_non_null[T, R](
    items: Iterable[T | None],
    func: Callable[[T], R],
    *,
    cmp_pos: int | None = None,
    arg_pos: None = None,
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[R]: ...
@overload
def gen_non_null[T](
    items: Iterable[Sequence[T] | None],
    func: None = None,
    *,
    cmp_pos: int | None = None,
    arg_pos: int = ...,
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[T]: ...
@overload
def gen_non_null[T, R](
    items: Iterable[Sequence[T] | None],
    func: Callable[[T], R],
    *,
    cmp_pos: int | None = None,
    arg_pos: int = ...,
    cmp_attr: str | None = None,
    arg_attr: None = None,
) -> Iterator[R]: ...
@overload
def gen_non_null[T](
    items: Iterable[T | None],
    func: None = None,
    *,
    cmp_pos: int | None = None,
    arg_pos: int | None = None,
    cmp_attr: str | None = None,
    arg_attr: str,
) -> Iterator[object]: ...
@overload
def gen_non_null[T, R](
    items: Iterable[T | None],
    func: Func[R],
    *,
    cmp_pos: int | None = None,
    arg_pos: int | None = None,
    cmp_attr: str | None = None,
    arg_attr: str,
) -> Iterator[R]: ...
def gen_non_null(  # noqa: C901
    items: Iterable[object],
    func: Func[object] | None = None,
    *,
    cmp_pos: int | None = None,
    arg_pos: int | None = None,
    cmp_attr: str | None = None,
    arg_attr: str | None = None,
) -> Iterator[object]:
    """
    Applies a function to each non-None item in an iterable.

    Similar to filter(None, iterable), but excludes ``None`` instead of falsy values.
    Positional selectors are applied before attribute selectors. A ``None`` intermediate
    value remains ``None``.

    Args:
        items: The source iterable.

    Keyword Args:
        func: Optional function applied to each selected value.
        cmp_pos: Item position to test for ``None``.
        arg_pos: Item position to yield (or pass to ``func``).
        cmp_attr: Attribute to test for ``None``.
        arg_attr: Attribute to yield (or pass to ``func``).

    Yields:
        Each selected non-None item, or ``func``'s result for it.
        Only the comparison value is checked for ``None``.

    Raises:
        TypeError: If a positional selector targets a non-sequence.
        AttributeError: If a selected attribute does not exist.

    Examples:
        >>> from types import SimpleNamespace
        >>>
        >>> list(gen_non_null([1, None, 0, 2]))
        [1, 0, 2]
        >>> "".join(gen_non_null(["a", None, 1], str))
        'a1'
        >>> pairs = [("a", 1), ("b", None), ("c", 0)]
        >>> list(gen_non_null(pairs, cmp_pos=1, arg_pos=0))
        ['a', 'c']
        >>> rows = [
        ...     SimpleNamespace(name="a", count=1),
        ...     SimpleNamespace(name="b", count=None)
        ... ]
        >>> list(gen_non_null(rows, cmp_attr="count", arg_attr="name"))
        ['a']

    """
    same = cmp_pos == arg_pos and cmp_attr == arg_attr
    has_cmp = cmp_pos is not None or cmp_attr is not None
    has_arg = arg_pos is not None or arg_attr is not None
    cmp_attr_only = cmp_pos is None and cmp_attr is not None
    arg_attr_only = arg_pos is None and arg_attr is not None

    pos_only = (
        cmp_pos is not None
        and arg_pos is not None
        and cmp_attr is None
        and arg_attr is None
    )

    cmp_field = cmp_attr if cmp_attr is not None else ""
    arg_field = arg_attr if arg_attr is not None else ""
    cmp_idx = cmp_pos if cmp_pos is not None else 0
    arg_idx = arg_pos if arg_pos is not None else 0
    cmp_msg = lambda item: f"Item {item!r} (via cmp_pos={cmp_pos})"
    arg_msg = lambda item: f"Item {item!r} (via arg_pos={arg_pos})"

    if pos_only:
        args = (func, items, cmp_idx, arg_idx)
        yield from _gen_non_null_positions(*args, what=cmp_msg, same=same)
    else:
        for item in items:
            if item is None:
                continue

            if cmp_attr_only:
                cmp = getattr(item, cmp_field)
            elif has_cmp:
                cmp = _get_value(item, cmp_pos, cmp_attr, cmp_msg)
            else:
                cmp = item

            if cmp is None:
                continue

            if same:
                arg = cmp
            elif arg_attr_only:
                arg = getattr(item, arg_field)
            elif has_arg:
                arg = _get_value(item, arg_pos, arg_attr, arg_msg)
            else:
                arg = item

            yield arg if func is None else func(arg)


def betwix[T](
    iterable: Iterable[T],
    start: str | None = None,
    stop: str | None = None,
    inc: bool = False,
) -> Iterator[T]:
    """
    Extracts elements from an iterable by value rather than position.

    Unlike ``islice``, the bounds match on an element's value.

    Args:
        iterable: The initial sequence.

    Keyword Args:
        start: The fragment to begin with (inclusive).
        stop: The fragment to finish at (exclusive).
        inc: Whether stop operates inclusively (useful if reading a file and
            the start and stop fragments are on the same line).

    Returns:
        The matching elements as an iterator.

    Examples:
        >>> from io import StringIO
        >>>
        >>> list(betwix('ABCDEFG', stop='C'))
        ['A', 'B']
        >>> list(betwix('ABCDEFG', 'C', 'E'))
        ['C', 'D']
        >>> list(betwix('ABCDEFG', 'C'))
        ['C', 'D', 'E', 'F', 'G']
        >>> f = StringIO('alpha\\n<beta>\\ngamma\\n')
        >>> list(betwix(f, '<', '>', True))
        ['<beta>\\n']
        >>> list(betwix('ABCDEFG', 'C', 'E', True))
        ['C', 'D', 'E']

    """

    def inc_takewhile(
        predicate: Callable[[T], bool], _iter: Iterable[T]
    ) -> Iterator[T]:
        for x in _iter:
            yield x

            if not predicate(x):
                break

    get_pred = lambda sentinel: lambda x: sentinel not in x
    pred = get_pred(stop)
    first = dropwhile(get_pred(start), iterable) if start else iterable

    if stop and inc:
        last: Iterator[T] = inc_takewhile(pred, first)
    elif stop:
        last = takewhile(pred, first)
    else:
        last = iter(first)

    return last


def partition[T](
    predicate: Callable[[T], bool] | None, values: Iterable[T]
) -> tuple[list[T], list[T]]:
    """
    Splits an iterable into matching and non-matching lists by a predicate.

    Args:
        predicate: The test applied to each element. ``None`` tests truthiness.
        values: The source iterable.

    Returns:
        A ``(matching, non_matching)`` pair of lists, each preserving order.

    Examples:
        >>> partition(lambda n: n % 2 == 0, [1, 2, 3, 4])
        ([2, 4], [1, 3])
        >>> partition(None, [0, 1, "", "x"])
        ([1, 'x'], [0, ''])

    """
    matching: list[T] = []
    non_matching: list[T] = []
    test = bool if predicate is None else predicate

    for item in values:
        (matching if test(item) else non_matching).append(item)

    return matching, non_matching


def gen_mismatches[V, K](
    get: Callable[[V, K], object], keys: Iterable[K], first: V, second: V
) -> Iterator[K]:
    """
    Generates each key whose looked-up value differs between two objects.

    Args:
        get: Looks up a key's value on an object, e.g., ``getattr``.
        keys: The keys to compare.
        first: The first object to look up.
        second: The second object to look up.

    Yields:
        Each key whose ``get`` value on ``first`` differs from its value on ``second``.

    Examples:
        >>> from operator import getitem
        >>>
        >>> old, new = {"a": 1, "b": 2}, {"a": 1, "b": 3}
        >>> list(gen_mismatches(getitem, ["a", "b"], old, new))
        ['b']

    """
    for key in keys:
        if get(first, key) != get(second, key):
            yield key


def sort_stably[T](items: Iterable[T]) -> tuple[T, ...]:
    """
    Sorts items in an order that does not depend on hash randomization.

    Items that cannot be compared with each other, such as a mix of types, are
    sorted by their ``repr`` instead.

    Args:
        items: The items to sort, such as a set.

    Returns:
        The items in a stable order.

    Examples:
        >>> sort_stably({"b", "a"})
        ('a', 'b')
        >>> sort_stably({1, "a"})
        ('a', 1)

    """
    listed = list(items)

    try:
        result = sorted(listed)  # pyright: ignore[reportArgumentType]
    except TypeError:
        result = sorted(listed, key=repr)

    return tuple(result)


def peek[T](source: Iterable[T], n: int) -> tuple[tuple[T, ...], Iterator[T]]:
    """
    Reads up to ``n`` items from ``source`` without losing them.

    Closing the resulting iterator does not close ``source``.

    Args:
        source: An iterable.
        n: The most items to read ahead.

    Returns:
        The items read ahead, and an iterator over ``source``.

    Examples:
        >>> head, stream = peek(iter("abc"), 2)
        >>> head, list(stream)
        (('a', 'b'), ['a', 'b', 'c'])
        >>> peek([], 2)[0]
        ()

    """
    stream = iter(source)
    head = tuple(islice(stream, n))
    return head, chain(head, stream)


def unzip[T, U](pairs: Iterable[tuple[T, U]]) -> tuple[list[T], list[U]]:
    """
    Splits pairs into a list of first elements and a list of second elements.

    Args:
        pairs: The pairs to split.

    Returns:
        The first elements and the second elements, each in input order.

    Examples:
        >>> unzip([("a", 1), ("b", 2)])
        (['a', 'b'], [1, 2])
        >>> unzip([])
        ([], [])

    """
    left: list[T] = []
    right: list[U] = []

    for a, b in pairs:
        left.append(a)
        right.append(b)

    return left, right


def fan_out[T](func: Callable[[T], T], item: T, *keys: int) -> Iterator[tuple[int, T]]:
    r"""
    Delivers the same item to a function once per key.

                /--> func(item) --> (key1, result)
               /
        item -----> func(item) --> (key2, result)
               \
                \--> func(item) --> (key3, result)

    Args:
        func: The function applied to ``item``.
        item: The value passed to ``func``.
        keys: The branches that receive it.

    Yields:
        Each key paired with its own result of ``func(item)``.

    Raises:
        PipelineError: If the function call fails.

    Examples:
        >>> from copy import copy
        >>>
        >>> dict(fan_out(copy, "a", 1, 2))
        {1: 'a', 2: 'a'}

    """
    for key in keys:
        try:
            yield key, func(item)
        except Exception as error:
            msg = "could not {} an item for branch {} of the fan-out"
            name = getattr(func, "__name__", repr(func))
            raise PipelineError(msg.format(name, key)) from error


def with_cause[E: BaseException](error: E, cause: BaseException) -> E:
    """
    Sets ``cause`` as the reason ``error`` is raised.

    Use this to store a new error in place of a caught one. E.g., if a read fails, and
    you want subsequent reads to raise a "stream closed" error caused by the failure.

    Use ``raise error from cause`` instead if you don't need to store ``error``. Use
    ``raise_translated`` instead to only translate some caught errors.

    Args:
        error: The error to raise in ``cause``'s place.
        cause: The error that ``error`` translates.

    Returns:
        ``error``, with ``cause`` as its ``__cause__``.

    Examples:
        >>> try:
        ...     raise OSError("read failed")
        ... except OSError as cause:
        ...     stored = with_cause(RuntimeError("stream closed"), cause)
        >>>
        >>> try:
        ...     raise stored
        ... except RuntimeError as error:
        ...     error.__cause__, error.__context__
        (OSError('read failed'), None)

    """
    error.__cause__ = cause
    return error


def raise_stored(failure: BaseException) -> NoReturn:
    """
    Raises a stored ``failure`` with the context it was stored with.

    Use this to reraise a caught error while handling another error. E.g., if a read
    fails, and you want the next read to raise that same error from an ``except`` block.
    A plain ``raise`` would replace ``failure``'s context with the error being handled.

    Use ``raise_failures`` instead to raise failures from the current call, or
    ``raise_translated`` to only translate some caught errors.

    Args:
        failure: The stored error to raise.

    Raises:
        BaseException: ``failure`` with its context intact.

    Examples:
        >>> try:
        ...     raise TimeoutError("connection timed out")
        ... except TimeoutError:
        ...     try:
        ...         raise OSError("read failed")
        ...     except OSError as failure:
        ...         stored = failure
        >>>
        >>> try:
        ...     try:
        ...         raise ValueError("bad item")
        ...     except ValueError:
        ...         raise_stored(stored)
        ... except OSError as error:
        ...     error.__cause__, error.__context__
        (None, TimeoutError('connection timed out'))
        >>>
        >>> try:
        ...     try:
        ...         raise ValueError("bad item")
        ...     except ValueError:
        ...         raise_stored(OSError("read failed"))
        ... except OSError as error:
        ...     error.__cause__, error.__context__
        (None, None)

    """
    context = failure.__context__

    try:
        raise failure
    finally:
        failure.__context__ = context


def raise_translated(error: BaseException | None, cause: BaseException) -> NoReturn:
    """
    Raises ``error`` from ``cause``, or ``cause`` itself if there is no ``error``.

    Use this to translate only some of the errors an ``except`` block catches. E.g., if
    a read fails, and you want a "stream closed" error only when the read overflowed,
    while any other failure propagates as is.

    Use ``raise error from cause`` instead to translate every caught error. To store
    ``error`` and raise it later, use ``with_cause``. To reraise a stored error, use
    ``raise_stored``. To raise failures from the current call, use ``raise_failures``.

    Args:
        error: The error to raise in ``cause``'s place, or ``None`` to raise ``cause``.
        cause: The caught error that ``error`` translates.

    Raises:
        BaseException: ``error`` with ``cause`` as its ``__cause__``, else ``cause``.

    Examples:
        >>> try:
        ...     try:
        ...         raise OSError("read failed")
        ...     except OSError as cause:
        ...         raise_translated(RuntimeError("stream closed"), cause)
        ... except RuntimeError as error:
        ...     error.__cause__, error.__context__
        (OSError('read failed'), OSError('read failed'))
        >>>
        >>> try:
        ...     try:
        ...         raise OSError("read failed")
        ...     except OSError as cause:
        ...         raise_translated(None, cause)
        ... except OSError as error:
        ...     error.__cause__, error.__context__
        (None, None)

    """
    if error is None:
        raise cause
    else:
        raise error from cause


def log_failures(
    msg: str, *failures: BaseException, primary: BaseException | None = None
) -> None:
    """
    Logs ``failures`` and notes each on ``primary``, if given.

    Use this when ``primary`` must stay the raised error, or nothing should raise. E.g.,
    if a read fails, and you want it raised even when the close after it fails.

    To raise failures when there is no ``primary``, use ``raise_failures``. When a
    failure is why an error is raised, use ``with_cause`` or ``raise ... from``.

    Args:
        msg: What caused ``failures``.
        failures: The raised errors.

    Keyword Args:
        primary: The error that stays primary, if any.

    Examples:
        >>> error = OSError("read failed")
        >>> log_failures("closing", OSError("close failed"), primary=error)
        >>> error.__notes__
        ["closing also failed: OSError('close failed')"]

    """
    for failure in failures:
        if primary is None:
            logger.warning(f"{msg} failed", exc_info=failure)
        else:
            primary.add_note(note := f"{msg} also failed: {failure!r}")
            logger.warning(note, exc_info=failure)


@overload
def raise_failures(
    msg: str, *failures: Exception, primary: BaseException, reraise: Literal[True]
) -> NoReturn: ...
@overload
def raise_failures(
    msg: str,
    *failures: Exception,
    primary: BaseException | None = None,
    reraise: bool = ...,
) -> None: ...
def raise_failures(
    msg: str,
    *failures: Exception,
    primary: BaseException | None = None,
    reraise: bool = False,
) -> None:
    """
    Raises ``failures``, or logs and notes each on ``primary``, if given.

    Use this when failures must raise unless there is a ``primary``. E.g., if a close
    fails, and you want it raised unless a read failed first.

    To never raise, use ``log_failures``. To raise an error stored from an earlier call,
    use ``raise_stored``. When a failure is why an error is raised, use ``with_cause``,
    ``raise_translated``, or ``raise ... from``.

    Closing a generator discards its exception and notes, so a ``GeneratorExit`` doesn't
    count as ``primary``.

    Args:
        msg: What caused ``failures``.
        failures: The raised errors.

    Keyword Args:
        primary: The error that stays primary, if any.
        reraise: Whether to raise ``primary`` after noting failures (default: False).

    Raises:
        BaseException: ``primary``, when ``reraise`` is True.
        Exception: The failure, when there is one and no ``primary``.
        ExceptionGroup: The failures, when there are several and no ``primary``.

    Examples:
        >>> failures = [OSError("flush failed"), OSError("close failed")]
        >>> error = OSError("read failed")
        >>> raise_failures("closing", *failures, primary=error)
        >>> for note in error.__notes__:
        ...     print(note)
        closing also failed: OSError('flush failed')
        closing also failed: OSError('close failed')
        >>> try:
        ...     raise_failures("closing", *failures)
        ... except ExceptionGroup as group:
        ...     print(group.message)
        ...     group.exceptions
        multiple errors closing
        (OSError('flush failed'), OSError('close failed'))

    """
    if primary is not None and not isinstance(primary, GeneratorExit):
        log_failures(msg, *failures, primary=primary)
    elif len(failures) == 1:
        raise failures[0]
    elif failures:
        raise ExceptionGroup(f"multiple errors {msg}", failures)

    if reraise and primary is not None:
        raise_stored(primary)


@contextmanager
def raising_lone_failure() -> Generator[None]:
    """
    Raises an exception group's lone failure as itself with its own context.

    Use this when, e.g., a task group's singular task failed. Several failures still
    arrive together as an ``ExceptionGroup``. To always raise the first failure, use
    ``raising_first_failure``.

    Examples:
        >>> with raising_lone_failure():
        ...     raise ExceptionGroup("one", [ValueError("bad")])
        Traceback (most recent call last):
        ValueError: bad

    """
    try:
        yield
    except BaseExceptionGroup as group:
        if len(group.exceptions) != 1:
            raise

        raise_stored(group.exceptions[0])


@contextmanager
def raising_first_failure(msg: str) -> Generator[None]:
    """
    Raises an exception group's first failure, with each other failure noted on it.

    Use this where callers expect one error however many tasks failed. To keep several
    failures together as a group, use ``raising_lone_failure``. Ignores groups holding
    something other than an ``Exception`` (e.g., a cancellation).

    Args:
        msg: What caused the failures.

    Raises:
        Exception: The group's first failure.

    Examples:
        >>> group = ExceptionGroup("two", [ValueError("bad"), OSError("worse")])
        >>>
        >>> try:
        ...     with raising_first_failure("mapping"):
        ...         raise group
        ... except ValueError as error:
        ...     error.__notes__
        ["mapping also failed: OSError('worse')"]

    """
    try:
        yield
    except ExceptionGroup as group:
        first, *rest = group.exceptions
        raise_failures(msg, *rest, primary=first, reraise=True)


def close_noting(
    close: Callable[[], object], msg: str, primary: BaseException | None = None
) -> None:
    """
    Closes a resource and raises its failure unless given ``primary`` to note it on.

    Use this to close after a failed read so the read error stays primary. A failure
    that isn't an ``Exception`` (e.g., a cancellation) doesn't count as ``primary`` and
    always propagates.

    To report failures already caught, use ``raise_failures`` or ``log_failures``.

    Args:
        close: Closes the resource.
        msg: What ``close`` does.

    Keyword Args:
        primary: The error that stays primary, if any.

    Raises:
        Exception: The close failure, when there is no ``primary``.

    Examples:
        >>> def close():
        ...     raise OSError("close failed")
        >>>
        >>> error = OSError("read failed")
        >>> close_noting(close, "closing the stream", primary=error)
        >>> error.__notes__
        ["closing the stream also failed: OSError('close failed')"]
        >>> try:
        ...     close_noting(close, "closing the stream")
        ... except OSError as failure:
        ...     failure
        OSError('close failed')

    """
    try:
        close()
    except Exception as failure:  # noqa: BLE001 (raised, or noted on the primary)
        raise_failures(msg, failure, primary=primary)


def has_open_resource(values: Iterable[object], *ignored: type) -> bool:
    """
    Checks whether any of ``values`` is a closable resource rather than a stream.

    A value of an ``ignored`` type never counts: pass generators, which close what
    they hold when garbage collected, and wrappers, which report their own leaks. Any
    other value with ``close`` or ``aclose`` does, such as a file, a response, or a
    cursor.

    Args:
        values: The values a wrapper would close.
        ignored: The types that are not resources.

    Examples:
        >>> from io import StringIO
        >>> from types import GeneratorType
        >>>
        >>> has_open_resource([(x for x in "ab"), None], GeneratorType)
        False
        >>> has_open_resource([StringIO("hi")], GeneratorType)
        True

    """
    closables = (v for v in values if hasattr(v, "close") or hasattr(v, "aclose"))
    return not all(isinstance(v, ignored) for v in closables)


def warn_unclosed(source: object, msg: str) -> None:
    """
    Warns that ``source`` was garbage collected while still holding a resource.

    Call it from a finalizer. The warning is attributed to the caller's line.

    Args:
        source: The object left unclosed.
        msg: The warning message.

    Examples:
        >>> import warnings
        >>>
        >>> with warnings.catch_warnings(record=True) as caught:
        ...     warnings.simplefilter("always")
        ...     warn_unclosed(object(), "unclosed stream")
        >>>
        >>> caught[0].category.__name__, str(caught[0].message)
        ('ResourceWarning', 'unclosed stream')

    """
    warnings.warn(msg, ResourceWarning, source=source, stacklevel=2)


class auto_close[T]:  # noqa: N801
    """
    Passes ``source`` through so it closes ``closables`` when iteration ends.

    Closes each closable on exhaustion, an early close, or an exception. Also closes
    ``source`` if it is closable. A ``close`` before the first read releases everything.
    Skips values with no closer (including ``None``). Once closed, the wrapper yields
    nothing more, like a closed generator.

    Use ``maybe_closing`` instead when the handle is consumed inside one ``with`` block.
    This wrapper is for a handle whose consumption is deferred.

    E.g., a parser that returns a lazy iterator over an open file keeps the file alive
    until the caller drains it. A ``with`` block would close it before the first read.
    Pass a second closable when a seekable copy is read but the original fetch must
    still be released.

    Args:
        source: The items to yield.
        closables: The values closed once iteration finishes.

    Keyword Args:
        bridge: Runs an awaitable to completion on an event loop. When given, a value
            that can only be closed asynchronously closes through it.

    Warns:
        ResourceWarning: If a wrapper holding a resource (not just generators or other
            wrappers) is read from but garbage collected before it finishes or closes.
            It closes either way, as an abandoned generator does.

    Raises:
        InvalidPipelineError: If ``source`` or a closable can only close asynchronously,
            or their close returns an awaitable and ``bridge`` is not set.

        Exception: If one close fails. If a read error precedes the failure, adds a note
            about the failure to the error.

        ExceptionGroup: If several closes fail.

    Examples:
        >>> from io import StringIO
        >>>
        >>> f = StringIO("hi")
        >>> list(auto_close(f))
        ['hi']
        >>> f.closed
        True

        # Closing before the first read
        >>> g, h = StringIO("hi"), StringIO("extra")
        >>> auto_close(g, h).close()
        >>> g.closed, h.closed
        (True, True)

        # Closing an async-only value through an event loop
        >>> from riko import run
        >>>
        >>> class Handle:
        ...     async def aclose(self):
        ...         print("closed")
        >>>
        >>> async def wait(close):
        ...     await close
        >>>
        >>> list(auto_close([1], Handle(), bridge=lambda close: run(wait, close)))
        closed
        [1]

    """

    __slots__ = ("_closers", "_open", "_started", "bridge", "closables", "source")

    def _gen_closers(self) -> Iterator[Callable[[], object]]:
        for value in chain([self.source], self.closables):
            if (closer := get_sync_closer(value)) is None:
                closer = get_async_closer(value)

                if closer is not None and self.bridge is None:
                    raise InvalidPipelineError(ASYNC_CLOSER_MSG)

            if closer is not None:
                yield closer

    def __init__(
        self,
        source: Iterable[T],
        *closables: object,
        bridge: Callable[[Awaitable[object]], object] | None = None,
    ) -> None:
        self.source: Iterator[T] = iter(source)
        distinct = unique_everseen((source, *closables), id)
        kept = (value for value in distinct if value is not self.source)
        self.closables: tuple[object, ...] = tuple(kept)
        self.bridge: Callable[[Awaitable[object]], object] | None = bridge
        self._open = [True]
        self._started = False
        self._closers = tuple(self._gen_closers())

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> T:
        if not self._open:
            raise StopIteration

        self._started = True

        try:
            item = next(self.source)
        except StopIteration:
            self.close()
            raise
        except BaseException as primary:
            close_noting(self.close, CLOSE_STREAM_MSG, primary=primary)
            raise

        return item

    def __del__(self) -> None:
        """Closes a started but unclosed wrapper, and warns if it holds a resource."""
        if getattr(self, "_started", False) and getattr(self, "_open", None):
            values = (getattr(self, "source", None), *getattr(self, "closables", ()))

            try:
                if has_open_resource(values, GeneratorType, auto_close):
                    msg = "unclosed auto_close stream. Exhaust or close it."
                    warn_unclosed(self, msg)
            except (TypeError, AttributeError):  # globals are None at exit
                pass
            finally:
                try:
                    self.close()
                except Exception:  # noqa: BLE001, S110 (a finalizer stays silent)
                    pass

    def close(self) -> None:
        """
        Closes the source and each closable (closing again does nothing).

        Raises:
            Exception: Whatever the one failing close raises.
            ExceptionGroup: If several closes fail.

        """
        failures: list[Exception] = []

        try:
            # A single atomic pop, so concurrent callers close only once.
            self._open.pop()
        except IndexError:
            pass
        else:
            for closer in self._closers:
                try:
                    result = closer()

                    if self.bridge is None:
                        require_value(result, ASYNC_CLEANUP_MSG)
                    elif isawaitable(result):
                        self.bridge(result)
                except Exception as error:  # noqa: BLE001 (raised after the loop)
                    failures.append(error)

        raise_failures(CLOSE_STREAM_MSG, *failures)


class maybe_closing[T: Closable | AnyIterable[object]]:  # noqa: N801
    """
    Closes ``value`` on exit when it has a ``close`` method.

    Unlike :func:`contextlib.closing`, a value with no closer (such as a plain iterator)
    passes through untouched. Callers needn't check first. Entering returns ``value``.
    When the block raises and closing fails too, the block's error propagates with the
    close failure noted on it.

    Args:
        value: The value to close on exit.

    Raises:
        InvalidPipelineError: If ``value`` can only close asynchronously, or its
            ``close`` returns an awaitable.

    Examples:
        >>> def gen():
        ...     yield 1
        ...     yield 2
        >>>
        >>> def main():
        ...     with maybe_closing(gen()) as stream:
        ...         for item in stream:
        ...             break
        ...
        ...     print(item, stream.gi_running, stream.gi_frame)
        >>>
        >>> main()
        1 False None

    """

    __slots__ = ("value",)

    def __init__(self, value: T) -> None:
        self.value = value

        if get_sync_closer(value) is None and get_async_closer(value) is not None:
            raise InvalidPipelineError(ASYNC_CLOSER_MSG)

    def __enter__(self) -> T:
        return self.value

    def __exit__(self, kind: object, error: BaseException | None, *_: object) -> None:
        closer, result = get_sync_closer(self.value), None

        try:
            result = None if closer is None else closer()
        except Exception as failure:  # noqa: BLE001 (noted on the primary or re-raised)
            raise_failures(CLOSE_STREAM_MSG, failure, primary=error)

        if result is not None:
            require_value(result, ASYNC_CLEANUP_MSG)


def _close_result[R](future: Future[R]) -> None:
    """Closes a finished future's unread result and logs failures."""
    close = None

    if not future.cancelled() and future.exception() is None:
        close = get_sync_closer(future.result())

    if close is not None:
        try:
            close()
        except Exception as failure:  # noqa: BLE001 (no reader is left to raise it to)
            log_failures("closing a read-ahead result", failure)


def _close_read_ahead[R](futures: Iterable[Future[R]]) -> None:
    """
    Closes read-ahead work no consumer will read.

    Cancels work not yet started. Work already running closes its result when it
    finishes. Closing never waits on a busy worker.
    """
    for future in futures:
        if not future.cancel():
            future.add_done_callback(_close_result)


# concurrent.futures.Executor.map (as of Python 3.14) leaves read-ahead results open on
# an early close. Replace by passing buffersize=as_maxsize(buffer) once it closes them.
def imap[T, R](
    pool: Executor, func: Callable[[T], R], source: Iterable[T], buffer: Limit
) -> Iterator[R]:
    """
    Generates ``func``'s results over ``source`` on ``pool``, in source order.

    Like ``multiprocessing.Pool.imap``, but for an ``Executor``. Unlike
    ``Executor.map``, maps lazily and pulls at most ``buffer`` items ahead. Closing the
    resulting stream early either cancels read-ahead work, or closes its results once
    they finish.

    Examples:
        >>> from concurrent.futures import ThreadPoolExecutor
        >>>
        >>> with ThreadPoolExecutor(2) as pool:
        ...     list(imap(pool, abs, [-1, -2, -3], 2))
        [1, 2, 3]

    """
    pending: deque[Future[R]] = deque()

    try:
        for item in source:
            pending.append(pool.submit(func, item))

            if len(pending) >= buffer:
                yield pending.popleft().result()

        while pending:
            yield pending.popleft().result()
    finally:
        _close_read_ahead(pending)


def imap_unordered[T, R](
    pool: Executor, func: Callable[[T], R], source: Iterable[T], buffer: Limit
) -> Iterator[R]:
    """
    Generates ``func``'s results over ``source`` on ``pool``, as they finish.

    Like ``multiprocessing.Pool.imap_unordered``, but for an ``Executor``. Unlike
    ``as_completed``, maps lazily and pulls at most ``buffer`` items ahead. Closing the
    resulting stream early either cancels read-ahead work, or closes its results once
    they finish.

    Examples:
        >>> from concurrent.futures import ThreadPoolExecutor
        >>>
        >>> with ThreadPoolExecutor(2) as pool:
        ...     sorted(imap_unordered(pool, abs, [-1, -2, -3], 2))
        [1, 2, 3]

    """
    done: SimpleQueue[Future[R]] = SimpleQueue()
    pending: set[Future[R]] = set()

    try:
        for item in source:
            future = pool.submit(func, item)
            pending.add(future)
            future.add_done_callback(done.put)

            if len(pending) >= buffer:
                future = done.get()
                pending.discard(future)
                yield future.result()

        while pending:
            future = done.get()
            pending.discard(future)
            yield future.result()
    finally:
        _close_read_ahead(pending)


class InContext[T]:
    """Reads and closes ``source`` in one ``contextvars`` context, on any thread."""

    __slots__ = ("context", "source")

    def __init__(self, context: Context, source: auto_close[T]) -> None:
        self.context: Context = context
        self.source: auto_close[T] = source

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> T:
        return self.context.run(next, self.source)

    def close(self) -> None:
        """Closes ``source`` in the context it is read in."""
        self.context.run(self.source.close)


def _start_stream[T, S](func: Callable[[T], Iterable[S]], item: T) -> Iterable[S]:
    """
    Starts ``func(item)``'s stream by reading its first result.

    A lazy stream (e.g., a fetch) does no work until it is read. Inside a worker pool,
    this does that work on the worker instead of in the consumer. The consumer then
    reads the rest. Each read and the close run in one copy of the context ``func``
    started in. A context variable set in one read stays set, and can be reset, in
    the next.

    Closes an empty or failing stream right away. Returns collections as is since they
    are already built (and picklable).

    Returns:
        The stream, first result included, or the collection ``func`` returned.

    Examples:
        >>> stream = _start_stream(lambda x: iter([x, x * 2]), 3)
        >>> list(stream)
        [3, 6]
        >>> _start_stream(lambda x: [x], 3)
        [3]

    """
    context = copy_context()
    results = context.run(func, item)

    if not isinstance(results, Collection):
        stream = auto_close(results)
        rest = context.run(peek, stream, 1)[1]
        results = auto_close(InContext(context, auto_close(rest, stream)))

    return results


def flat_map[T, S](
    func: Callable[[T], Iterable[S]],
    source: Iterable[T],
    *,
    ordered: bool = True,
    pool: Executor,
    buffer: Limit,
) -> Iterator[S]:
    """
    Maps ``func`` over ``source`` on a worker pool and flattens the per-item results.

    Pulls the source no more than ``buffer`` items ahead. Mapped streams can share one
    pool and chain freely. Closing the resulting stream early cancels read-ahead work,
    or closes its results once they finish.

    A worker reads only the first result of each item's stream. The consumer's thread
    reads the rest as the resulting stream is read. ``func``'s stream must not depend on
    which thread reads it (e.g., thread-locals).

    Args:
        func: Returns the results for one item.
        source: The items to map.

    Keyword Args:
        ordered: Whether items keep source order (default: True).
        pool: Runs the item calls.
        buffer: The most items read ahead of the consumer (``math.inf`` for no bound).

    Yields:
        Each result item, in source order when ``ordered`` and in completion order
        otherwise.

    Examples:
        >>> from concurrent.futures import ThreadPoolExecutor
        >>>
        >>> with ThreadPoolExecutor(2) as pool:
        ...     list(flat_map(lambda x: [x, x], [1, 2], pool=pool, buffer=2))
        [1, 1, 2, 2]

    """
    mapper = imap if ordered else imap_unordered
    mapped = mapper(pool, partial(_start_stream, func), source, buffer)

    with maybe_closing(mapped):
        for results in mapped:
            yield from results
