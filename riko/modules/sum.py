# vim: sw=4:ts=4:expandtab
"""
Sums fields of the items in a stream.

Examples:

    Basic usage::

        >>> from riko.modules.sum import pipe
        >>>
        >>> stream = pipe({"content": x} for x in range(5))
        >>> next(stream)["sum"]
        Decimal('10')

Attributes:

    OPTS: Operator decoration options.
    DEFAULTS: Default operator configuration.

"""

from __future__ import annotations

from contextlib import suppress
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from riko.base._logging import get_logger
from riko.types._options import DecorationOptions, Defaults

from ._decorators import operator
from ._sortutils import group_by, keep_keyed

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from logging import Logger

    from riko.coercion._configs import SumObjconf
    from riko.types._streams import Item, Stream
    from riko.types._wrappers import PipeTuples

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = DecorationOptions()
DEFAULTS: Defaults = {"sum_key": "content", "group_key": None}


def _tally(items: Iterable[Item], sum_key: str) -> tuple[Decimal, int]:
    """Gets the ``sum_key`` total and the number of invalid values skipped."""
    total, skipped = Decimal(0), 0

    for item in items:
        value = item.get(sum_key)
        number = None

        if isinstance(value, (int, float, str, Decimal)):
            with suppress(InvalidOperation):
                number = Decimal(value)

        if number is None:
            skipped += 1
        else:
            total += number

    return total, skipped


def parser(
    stream: Stream, objconf: SumObjconf, tuples: PipeTuples, **kwargs: object
) -> Decimal | Iterator[dict[str, Decimal]]:
    """
    Sums the ``sum_key`` field, optionally grouping by ``group_key``.

    Warns and skips missing or non-numeric ``sum_key`` values and items without a
    ``group_key`` value.

    Args:

        stream: The input stream. Note: this shares the `tuples` iterator, so consuming
            it consumes `tuples` as well.

        objconf: the item independent configuration.

        tuples: Iterable of (item, objconf). `item` is an element in the input stream.
            Note: this shares the `stream` iterator, so consuming it consumes `stream`
            as well.

    Returns:

        ``{value: sum}`` per group when ``group_key`` is given, otherwise the total
        sum

    Returns:

        - ``Iterator[{<group>: <sum>}]`` when ``group_key`` is set
        - ``<sum>`` when ``group_key`` is unset

    Examples:

        >>> from itertools import repeat
        >>> from meza.fntools import Objectify
        >>>
        >>> stream = ({"content": x} for x in range(5))
        >>> objconf = Objectify({"sum_key": "content"})
        >>> tuples = zip(stream, repeat(objconf))
        >>> parser(stream, objconf, tuples)
        Decimal('10')
        >>> objconf = Objectify({"sum_key": "amount", "group_key": "x"})
        >>> items = [
        ...     {"amount": 2, "x": "one"},
        ...     {"amount": 1, "x": "one"},
        ...     {"amount": 2, "x": "two"},
        ... ]
        >>> tuples = zip(items, repeat(objconf))
        >>> summed = parser(items, objconf, tuples)
        >>> next(summed)
        {'one': Decimal('3')}
        >>> next(summed)
        {'two': Decimal('2')}

    """
    sum_key = objconf.sum_key
    group_key = objconf.group_key

    if group_key is None:
        summed, skipped = _tally(stream, sum_key)
    else:
        grouped = group_by(keep_keyed(stream, group_key, "sum"), group_key)
        tallies = [(key, *_tally(group, sum_key)) for key, group in grouped]
        summed = iter([{key: total} for key, total, _ in tallies])
        skipped = sum(count for *_, count in tallies)

    if skipped:
        noun = "value" if skipped == 1 else "values"
        msg = f"sum skipped {skipped} missing or non-numeric {sum_key!r} {noun}"
        logger.warning(msg)

    return summed


@operator(DEFAULTS, is_async=True, **OPTS)
def async_pipe(*args: Any, **kwargs: object) -> Decimal | Iterator[dict[str, Decimal]]:
    """
    Asynchronously sums fields of the items in a stream.

    Not lazy when ``group_key`` is set: grouping holds every item in memory.
    Without it the sum streams in constant memory, but still consumes the
    whole source before returning.

    Args:

        items (Feed): The input stream.

        conf (dict): The module configuration.

            sum_key (str): Field to sum. Warns and skips missing or non-numeric values
                (default: "content").

            group_key (str): Field to sum by. Groups items in the stream by that field's
                value and reports a sum for each group. Warns and skips items without a
                value (default: None).

        context (Context): the run environment

    Kwargs:

        assign (str): Field the sum is assigned to. Ignored when ``group_key`` is set
            (each group's value names its sum instead) or ``emit`` is True (default:
            "sum").

        emit (bool): Whether to emit the sum directly rather than assign it. Ignored
            when ``group_key`` is set. Overrides ``assign`` (default: False).

    Yields:

        - ``{<group>: <sum>}`` when ``group_key`` is set
        - ``{<assign>: <sum>}`` when ``emit`` is False and ``group_key`` is unset
        - ``<sum>`` when ``emit`` is True and ``group_key`` is unset

    Examples:

        >>> from riko import run
        >>>
        >>> items = ({"content": x} for x in range(5))
        >>> stream = async_pipe(items)
        >>> run(anext, stream)["sum"]
        Decimal('10')

    """
    return parser(*args, **kwargs)


@operator(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Decimal | Iterator[dict[str, Decimal]]:
    """
    Sums fields of the items in a stream.

    Not lazy when ``group_key`` is set: grouping holds every item in memory.
    Without it the sum streams in constant memory, but still consumes the
    whole source before returning.

    Args:

        items (Items): The input stream.

        conf (dict): The module configuration.

            sum_key (str): Field to sum. Warns and skips missing or non-numeric values
                (default: "content").

            group_key (str): Field to sum by. Groups items in the stream by that field's
                value and reports a sum for each group. Warns and skips items without a
                value (default: None).

        context (Context): the run environment

    Kwargs:

        assign (str): Field the sum is assigned to. Ignored when ``group_key`` is set
            (each group's value names its sum instead) or ``emit`` is True (default:
            "sum").

        emit (bool): Whether to emit the sum directly rather than assign it. Ignored
            when ``group_key`` is set. Overrides ``assign`` (default: False).

    Yields:

        - ``{<group>: <sum>}`` when ``group_key`` is set
        - ``{<assign>: <sum>}`` when ``emit`` is False and ``group_key`` is unset
        - ``<sum>`` when ``emit`` is True and ``group_key`` is unset

    Examples:

        >>> stream = ({"content": x} for x in range(5))
        >>> next(pipe(stream))["sum"]
        Decimal('10')

        # Sum by group:
        >>> items = [
        ...     {"amount": 2, "x": "one"},
        ...     {"amount": 1, "x": "one"},
        ...     {"amount": 2, "x": "two"},
        ... ]
        >>> summed = pipe(items, conf={"sum_key": "amount", "group_key": "x"})
        >>> next(summed)
        {'one': Decimal('3')}
        >>> next(summed)
        {'two': Decimal('2')}

    """
    return parser(*args, **kwargs)
