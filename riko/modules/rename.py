# vim: sw=4:ts=4:expandtab
"""
Renames, copies, or deletes item fields.

Each rule maps an existing ``field`` onto a ``newval``. Omit ``newval`` to delete the
field instead, or set ``copy`` to keep the original alongside the new one. Useful when
input data is not in RSS form and you want to reshape it into RSS.

Examples:
    Basic usage::

        >>> from riko.modules.rename import pipe
        >>>
        >>> conf = {"rule": {"field": "content", "newval": "greeting"}}
        >>> item = {"content": "hello world"}
        >>> next(pipe(item, conf=conf))
        {'greeting': 'hello world'}

Attributes:
    OPTS: Processor decoration options.
    DEFAULTS: Default processor configuration.

"""

from __future__ import annotations

from functools import reduce
from typing import TYPE_CHECKING, Any

from riko.bado.itertools import coop_reduce
from riko.base._logging import get_logger
from riko.base._sentinels import MISSING
from riko.parsing._dotdict import DotDict

from ._decorators import processor

if TYPE_CHECKING:
    from collections.abc import Sequence
    from logging import Logger

    from riko.coercion._configs import RenameObjconf
    from riko.types._options import DecorationOptions, Defaults
    from riko.types._streams import Item
    from riko.types.modules import RenameConfRule

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = {"extract": "rule", "listize": True, "emit": True}
DEFAULTS: Defaults = {}


def _reducer(item: Item, rule: RenameConfRule) -> Item:
    reduced = DotDict(item)
    value = reduced.get(rule.field, MISSING)

    if not rule.copy:
        reduced.delete(rule.field)

    if rule.newval is not None and value is not MISSING:
        reduced.set(rule.newval, value)

    return reduced


async def async_parser(
    item: Item,
    rules: Sequence[RenameConfRule],
    objconf: RenameObjconf,
    **kwargs: object,
) -> Item:
    """
    Asynchronously applies each rename rule in turn to ``item``.

    Args:
        item: The entry to process.
        rules: The parsed rename rules.
        objconf: The module configuration. Unused.

    Returns:
        The item with each rule applied.

    Examples:
        >>> from riko import run
        >>> from meza.fntools import Objectify
        >>>
        >>> async def main():
        ...     item = {"content": "hello world"}
        ...     rule = {"field": "content", "newval": "greeting"}
        ...     result = await async_parser(item, [Objectify(rule)], None, stream=item)
        ...     print(result)
        >>>
        >>> run(main)
        {'greeting': 'hello world'}

    """
    return await coop_reduce(_reducer, rules, item)


def parser(
    item: Item,
    rules: Sequence[RenameConfRule],
    objconf: RenameObjconf,
    **kwargs: object,
) -> Item:
    """
    Applies each rename rule in turn to ``item``.

    Args:
        item: The entry to process.
        rules: The parsed rename rules.
        objconf: The module configuration. Unused.

    Returns:
        The item with each rule applied.

    Examples:
        >>> from meza.fntools import Objectify
        >>>
        >>> item = {"content": "hello world"}
        >>> rule = {"field": "content", "newval": "greeting"}
        >>> args = [item, [Objectify(rule)], None]
        >>> parser(*args, stream=item)
        {'greeting': 'hello world'}

    """
    return reduce(_reducer, rules, item)


@processor(DEFAULTS, is_async=True, **OPTS)
async def async_pipe(*args: Any, **kwargs: object) -> Item:
    """
    Asynchronously renames, copies, or deletes item fields.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            rule (dict | list[dict]): The rename criteria. Required.

                field (str): Item field to rename, copy, or delete.

                newval (str): New field name. A dotted path nests, e.g., ``"a.b"``
                    yields ``{"a": {"b": <value>}}``. An all-digit path indexes a list,
                    e.g., ``"rows.0"`` names the first row. Omit to delete ``field``
                    instead (default: None).

                copy (bool): Whether to keep ``field`` as well as adding ``newval``
                    (default: False).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the rewritten item is nested under. Ignored when
            ``emit`` is True (default: "rename").

        emit (bool): Whether to emit the rewritten item directly rather than
            nest it. Overrides ``assign`` (default: True).

    Yields:
        - the rewritten ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Raises:
        TypeError: If ``conf`` has no ``rule`` key.

    Notes:
        A rule naming a field the item lacks is skipped, leaving the item
        untouched.

    Examples:
        >>> from riko import run
        >>>
        >>> conf = {"rule": {"field": "content", "newval": "greeting"}}
        >>> stream = async_pipe({"content": "hello world"}, conf=conf)
        >>> run(anext, stream)["greeting"]
        'hello world'

    """
    return await async_parser(*args, **kwargs)


@processor(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Item:
    """
    Renames, copies, or deletes item fields.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            rule (dict | list[dict]): The rename criteria. Required.

                field (str): Item field to rename, copy, or delete.

                newval (str): New field name. A dotted path nests, e.g., ``"a.b"``
                    yields ``{"a": {"b": <value>}}``. An all-digit path indexes a list,
                    e.g., ``"rows.0"`` names the first row. Omit to delete ``field``
                    instead (default: None).

                copy (bool): Whether to keep ``field`` as well as adding ``newval``
                    (default: False).

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the rewritten item is nested under. Ignored when
            ``emit`` is True (default: "rename").

        emit (bool): Whether to emit the rewritten item directly rather than
            nest it. Overrides ``assign`` (default: True).

    Yields:
        - the rewritten ``Item`` when ``emit`` is True (default)
        - ``{<assign>: Item}`` when ``emit`` is False

    Raises:
        TypeError: If ``conf`` has no ``rule`` key.

    Notes:
        A rule naming a field the item lacks is skipped, leaving the item
        untouched.

    Examples:
        >>> rule = {"field": "content", "newval": "greeting"}
        >>> item = {"content": "hello world"}
        >>> next(pipe(item, conf={"rule": rule}))
        {'greeting': 'hello world'}
        >>> conf = {"rule": {"field": "content"}}
        >>> next(pipe({"content": "hello world"}, conf=conf))
        {}
        >>> rule["copy"] = True
        >>> result = pipe({"content": "hello world"}, conf={"rule": rule})
        >>> sorted(next(result))
        ['content', 'greeting']

    """
    return parser(*args, **kwargs)
