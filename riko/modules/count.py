# vim: sw=4:ts=4:expandtab
"""
Counts the number of items in a stream.

Examples:
    Basic usage::

        >>> from riko.modules.count import pipe
        >>>
        >>> items = [{"x": x} for x in range(5)]
        >>> next(pipe(items))["count"]
        5

Attributes:
    OPTS: Operator decoration options.
    DEFAULTS: Default operator configuration.

"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from more_itertools import ilen

from riko.base._logging import get_logger

from ._decorators import operator
from ._sortutils import gen_keyed

if TYPE_CHECKING:
    from collections.abc import Iterator
    from logging import Logger

    from riko.types._options import DecorationOptions, Defaults
    from riko.types._streams import Stream
    from riko.types._wrappers import PipeTuples

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = {"extract": "count_key"}
DEFAULTS: Defaults = {"count_key": None}


def parser(
    stream: Stream, count_key: str | None, tuples: PipeTuples, **kwargs: object
) -> int | Iterator[dict[str, int]]:
    """
    Counts items, optionally grouping them by a field.

    Args:
        stream: The input stream. Note: this shares the `tuples` iterator, so consuming
            it consumes `tuples` as well.

        count_key: Field to group items before counting. Warns and skips items without a
            value for it.

        tuples: Iterable of (item, objconf). `item` is an element in the input stream.
            Note: this shares the `stream` iterator, so consuming it consumes `stream`
            as well.

    Returns:
        - ``Iterator[{<group>: <count>}]`` when ``count_key`` is set
        - ``<count>`` when ``count_key`` is unset

    Examples:
        >>> from itertools import repeat
        >>>
        >>> stream = ({"x": x} for x in range(5))
        >>> tuples = zip(stream, repeat(None))
        >>> parser(stream, None, tuples)
        5
        >>> count_key = "word"
        >>> items = [{"word": "two"}, {"word": "one"}, {"word": "two"}]
        >>> tuples = zip(items, repeat(count_key))
        >>> counted = parser(items, count_key, tuples)
        >>> next(counted)
        {'two': 2}
        >>> next(counted)
        {'one': 1}

    """
    if count_key is not None:
        counts = Counter(key for key, _ in gen_keyed(stream, count_key, "count"))
        counted = ({key: count} for key, count in counts.items())
    else:
        counted = ilen(stream)

    return counted


@operator(DEFAULTS, is_async=True, **OPTS)
def async_pipe(*args: Any, **kwargs: object) -> int | Iterator[dict[str, int]]:
    """
    Asynchronously counts items in a stream.

    Not lazy: materializes the source and cannot be used on an unbounded stream. A count
    by ``count_key`` holds the entire input in memory first.

    Args:
        items (Feed): The input stream.

        conf (dict): The module configuration.

            count_key (str): Field to count by. Groups items in the stream by that
                field's value and reports a count for each group. Warns and skips items
                without a value (default: None).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the count is assigned to. Ignored when ``count_key`` is set
            (each group's value names its count instead) or ``emit`` is True (default:
            "count").

        emit (bool): Whether to emit the count directly rather than assign it. Ignored
            when ``count_key`` is set. Overrides ``assign`` (default: False).

    Yields:
        - ``{<group>: <count>}`` when ``count_key`` is set
        - ``{<assign>: <count>}`` when ``emit`` is False and ``count_key`` is unset
        - ``<count>`` when ``emit`` is True and ``count_key`` is unset

    Examples:
        >>> from riko import run
        >>>
        >>> async def gen_items():
        ...     for x in range(3):
        ...         yield {"x": x}
        >>>
        >>> run(anext, async_pipe(gen_items()))
        {'count': 3}

    """
    return parser(*args, **kwargs)


@operator(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> int | Iterator[dict[str, int]]:
    """
    Counts items in a stream.

    Not lazy: reads the whole source before yielding, so it cannot be used on an
    unbounded stream.

    Args:
        items (Items): The input stream.

        conf (dict): The module configuration.

            count_key (str): Field to count by. Groups items in the stream by that
                field's value and reports a count for each group. Warns and skips items
                without a value (default: None).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the count is assigned to. Ignored when ``count_key`` is set
            (each group's value names its count instead) or ``emit`` is True (default:
            "count").

        emit (bool): Whether to emit the count directly rather than assign it. Ignored
            when ``count_key`` is set. Overrides ``assign`` (default: False).

    Yields:
        - ``{<group>: <count>}`` when ``count_key`` is set
        - ``{<assign>: <count>}`` when ``emit`` is False and ``count_key`` is unset
        - ``<count>`` when ``emit`` is True and ``count_key`` is unset

    Examples:
        >>> items = [{"x": x} for x in range(5)]
        >>> next(pipe(items, emit=True))
        5
        >>> next(pipe(items))["count"]
        5

        # Assign the count to "content":
        >>> next(pipe(items, assign="content"))
        {'content': 5}

        # Count by the "word" field:
        >>> items = [{"word": "two"}, {"word": "one"}, {"word": "two"}]
        >>> counted = pipe(items, conf={"count_key": "word"})
        >>> next(counted)
        {'two': 2}
        >>> next(counted)
        {'one': 1}

    """
    return parser(*args, **kwargs)
