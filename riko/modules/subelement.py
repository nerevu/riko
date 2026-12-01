# vim: sw=4:ts=4:expandtab
"""
Extracts sub-elements buried in an item's hierarchy.

``path`` names the element to pull out, and everything above it is discarded.
Feeding a item the path ``"stanzas.verses"`` yields each verse of each stanza
on its own. It drops the stanza and all other first level fields.

Examples:
    Basic usage::

        >>> from riko.modules.subelement import pipe
        >>>
        >>> sonnet = {
        ...     "author": "William Shakespeare",
        ...     "title": "Sonnet 21",
        ...     "stanzas": [
        ...         {"id": "st1", "verses": ["st1v1", "st1v2", "st1v3"]},
        ...         {"id": "st2", "verses": ["st2v1", "st2v2", "st2v3"]},
        ...     ],
        ... }
        >>>
        >>> next(pipe(sonnet, conf={"path": "stanzas.verses"}))
        {'content': 'st1v1'}

Attributes:
    OPTS: Processor decoration options.
    DEFAULTS: Default processor configuration.

"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

from riko.base._logging import get_logger
from riko.base._require_guards import require_conf_key
from riko.base._sentinels import MISSING
from riko.coercion._sequences import gen_items

from ._decorators import processor

if TYPE_CHECKING:
    from collections.abc import Sequence
    from logging import Logger

    from riko.coercion._configs import SubelementObjconf
    from riko.types._options import DecorationOptions, Defaults
    from riko.types._streams import Item, StreamOrValueStream
    from riko.types._values import RikoValue

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = {"emit": True}
DEFAULTS: Defaults = {"token_key": "content"}


def parser(
    item: Item, extraction: object, objconf: SubelementObjconf, **kwargs: RikoValue
) -> StreamOrValueStream:
    """
    Extracts the element ``path`` names from ``item``.

    Args:
        item: The entry to process.
        extraction: The extracted conf value. Unused.
        objconf: The module configuration: `path` and `token_key`.

    Returns:
        The extracted flattened tokens. A path holding ``None`` gives one ``None``
        token. A path the item lacks gives nothing.

    Raises:
        TypeError: If ``conf`` has no ``path`` key.

    Examples:
        >>> from riko.parsing._dotdict import DotDict
        >>> from meza.fntools import Objectify
        >>>
        >>> conf = {"path": "stanzas.verses", "token_key": "content"}
        >>> objconf = Objectify(conf)
        >>> stanza = {"verses": ["verse1", "verse2"]}
        >>>
        >>> next(parser(DotDict({"stanzas": [stanza]}), None, objconf))
        {'content': 'verse1'}
        >>> next(parser(DotDict({"stanzas": stanza}), None, objconf))
        {'content': 'verse1'}
        >>> sonnet = DotDict({"stanzas": {"verses": "verse1"}})
        >>> next(parser(sonnet, None, objconf))
        {'content': 'verse1'}
        >>> list(parser(DotDict({"stanzas": {"verses": None}}), None, objconf))
        [{'content': None}]
        >>> list(parser(DotDict({"stanzas": {}}), None, objconf))
        []

    """
    raw: str | Sequence[str] = require_conf_key(objconf, "path", "subelement")
    path = raw if isinstance(raw, str) else ".".join(raw)
    element = item.get(path, MISSING, **kwargs)
    content = None if element is MISSING else typing.cast("RikoValue", element)  # noqa: TID251
    return gen_items(content, objconf.token_key, yield_if_none=element is not MISSING)


@processor(DEFAULTS, is_async=True, **OPTS)
def async_pipe(*args: Any, **kwargs: RikoValue) -> StreamOrValueStream:
    """
    Asynchronously extracts sub-elements from an item.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            path (str | list[str]): Dotted path into the item to the element to extract.
                A list is joined with dots. Required.

            token_key (str): Field each token is assigned to, or None to yield the raw
                text instead of a dict (default: "content").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the tokens are nested under. Ignored when ``emit``
            is True (default: "subelement").

        emit (bool): Whether to emit each token directly rather than nest them.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<token>`` when ``emit`` is True (default)
        - ``{<assign>: <token>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<token>, ...]}`` when ``emit`` is False and
          item is given

    Raises:
        TypeError: If ``conf`` has no ``path`` key.

    Notes:
        Nested lists are flattened and ``None`` values inside them are dropped. So
        tokens arrive as one flat stream. A path holding ``None`` yields one ``None``
        token, but a path the item lacks yields nothing.

    Examples:
        >>> from riko import run
        >>>
        >>> sonnet = {"stanzas": [{"verses": ["verse1", "verse2"]}]}
        >>> stream = async_pipe(sonnet, conf={"path": "stanzas.verses"})
        >>> run(anext, stream)
        {'content': 'verse1'}

    """
    return parser(*args, **kwargs)


@processor(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: RikoValue) -> StreamOrValueStream:
    """
    Extracts sub-elements from an item.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            path (str | list[str]): Dotted path into the item to the element to extract.
                A list is joined with dots. Required.

            token_key (str): Field each token is assigned to, or None to yield the raw
                text instead of a dict (default: "content").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field the tokens are nested under. Ignored when ``emit``
            is True (default: "subelement").

        emit (bool): Whether to emit each token directly rather than nest them.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<token>`` when ``emit`` is True (default)
        - ``{<assign>: <token>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<token>, ...]}`` when ``emit`` is False and
          item is given

    Raises:
        TypeError: If ``conf`` has no ``path`` key.

    Notes:
        Nested lists are flattened and ``None`` values inside them are dropped. So
        tokens arrive as one flat stream. A path holding ``None`` yields one ``None``
        token, but a path the item lacks yields nothing.

    Examples:
        >>> sonnet = {
        ...     "author": "William Shakespeare",
        ...     "title": "Sonnet 21",
        ...     "stanzas": [
        ...         {"id": "st1", "verses": ["st1v1", "st1v2", "st1v3"]},
        ...         {"id": "st2", "verses": ["st2v1", "st2v2", "st2v3"]},
        ...         {"id": "st3", "verses": ["st3v1", "st3v2", "st3v3"]},
        ...     ],
        ... }
        >>>
        >>> conf = {"path": "stanzas.verses"}
        >>> verses = list(pipe(sonnet, conf=conf))
        >>> len(verses)
        9
        >>> verses[0], verses[8]
        ({'content': 'st1v1'}, {'content': 'st3v3'})
        >>> conf.update({"token_key": "verse"})
        >>> next(pipe(sonnet, conf=conf))
        {'verse': 'st1v1'}
        >>> conf.update({"token_key": None})
        >>> next(pipe(sonnet, conf=conf))
        'st1v1'

    """
    return parser(*args, **kwargs)
