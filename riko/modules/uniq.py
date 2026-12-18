# vim: sw=4:ts=4:expandtab
"""
Filters out non unique items from a stream according to a specified field.

Deduplication is windowed: only the last ``limit`` values are remembered. A duplicate
that falls outside the window is yielded again. A ``limit`` of ``math.inf`` remembers
every value. The sync pipe is lazy, and its memory is bounded by ``limit``. The async
pipe reads its whole source upfront. Values match only when their types match too. E.g.,
``0``, ``False``, and ``0.0`` are all unique.

Examples:
    Basic usage::

        >>> from riko.modules.uniq import pipe
        >>>
        >>> items = ({"x": x, "mod": x % 2} for x in range(5))
        >>> list(pipe(items, conf={"uniq_key": "mod"}))
        [{'x': 0, 'mod': 0}, {'x': 1, 'mod': 1}]

Attributes:
    OPTS: Operator decoration options.
    DEFAULTS: Default operator configuration.

"""

from __future__ import annotations

from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from riko.base._canonical import canonical_key
from riko.base._config import require_limit
from riko.base._logging import get_logger
from riko.types._options import DecorationOptions, Defaults

from ._decorators import operator

if TYPE_CHECKING:
    from logging import Logger

    from riko.coercion._configs import UniqObjconf
    from riko.types._streams import Stream
    from riko.types._wrappers import PipeTuples

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = DecorationOptions()
DEFAULTS: Defaults = {"uniq_key": "content", "limit": 1024}


def parser(
    stream: Stream, objconf: UniqObjconf, tuples: PipeTuples, **kwargs: object
) -> Stream:
    """
    Filters the stream to items whose ``uniq_key`` value was not yielded recently.

    Args:
        stream: The input stream. Note: this shares the `tuples` iterator, so consuming
            it consumes `tuples` as well.

        objconf: The module configuration: `uniq_key` and `limit`.

        tuples: Iterable of (item, objconf). `item` is an element in the input stream.
            Note: this shares the `stream` iterator, so consuming it consumes `stream`
            as well.

    Yields:
        Each item whose ``uniq_key`` value is not among the last ``limit`` values
        already yielded. A suppressed repeat does not refresh its value's place in that
        window.

    Raises:
        TypeError: If ``limit`` is a bool or neither an integer nor ``math.inf``.
        ValueError: If ``limit`` is 0 or negative.

    Examples:
        >>> from itertools import repeat
        >>> from meza.fntools import Objectify
        >>>
        >>> conf = {"uniq_key": "mod", "limit": 256}
        >>> objconf = Objectify(conf)
        >>> kwargs = {"conf": conf}
        >>> stream = ({"x": x, "mod": x % 2} for x in range(5))
        >>> tuples = zip(stream, repeat(objconf))
        >>> list(parser(stream, objconf, tuples, **kwargs))
        [{'x': 0, 'mod': 0}, {'x': 1, 'mod': 1}]
        >>> objconf = Objectify({"uniq_key": "k", "limit": 2})
        >>> stream = ({"k": k} for k in "ABACA")
        >>> tuples = zip(stream, repeat(objconf))
        >>> [item["k"] for item in parser(stream, objconf, tuples)]
        ['A', 'B', 'C', 'A']

    """
    limit = require_limit(objconf.limit)

    # deque performs full scans for `in`, and dict rescans the deleted slots on key
    # eviction. OrderedDict does both in O(1).
    seen: OrderedDict[bytes | int, None] = OrderedDict()

    for item in stream:
        key = canonical_key(item.get(objconf.uniq_key))

        if key not in seen:
            seen[key] = None

            if len(seen) > limit:
                seen.popitem(last=False)

            yield item


@operator(DEFAULTS, is_async=True, **OPTS)
def async_pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Asynchronously filters out non unique items according to a specified field.

    Not lazy: the whole source is read before the first item is yielded. An endless
    source never returns. Bound one with ``timeout`` instead.

    Args:
        items (Feed): The input stream.

        conf (dict): The module configuration.

            uniq_key (str): Field which should be unique (default: "content").

            limit (Limit): Number of recently yielded values to remember, or
                ``math.inf`` to remember them all. A duplicate that falls outside this
                window is yielded again (default: 1024).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each item is nested under. Ignored when ``emit`` is
            True (default: "uniq").

        emit (bool): Whether to emit each item directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Examples:
        >>> from riko import alist, run
        >>>
        >>> items = ({"x": x, "mod": x % 2} for x in range(5))
        >>> stream = async_pipe(items, conf={"uniq_key": "mod"})
        >>> [i["mod"] for i in run(alist, stream)]
        [0, 1]

    """
    return parser(*args, **kwargs)


@operator(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Filters out non unique items according to a specified field.

    Lazy: items stream through and memory is bounded by ``limit``.

    Args:
        items (Items): The input stream.

        conf (dict): The module configuration.

            uniq_key (str): Field which should be unique (default: "content").

            limit (Limit): Number of recently yielded values to remember, or
                ``math.inf`` to remember them all. A duplicate that falls outside this
                window is yielded again (default: 1024).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each item is nested under. Ignored when ``emit`` is
            True (default: "uniq").

        emit (bool): Whether to emit each item directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Examples:
        >>> items = [{"content": x, "mod": x % 2} for x in range(5)]
        >>> list(pipe(items, conf={"uniq_key": "mod"}))
        [{'content': 0, 'mod': 0}, {'content': 1, 'mod': 1}]
        >>> stream = pipe(items)
        >>> next(stream)
        {'content': 0, 'mod': 0}
        >>> [item["content"] for item in stream]
        [1, 2, 3, 4]

    """
    return parser(*args, **kwargs)
