# vim: sw=4:ts=4:expandtab
"""
Splits a string into tokens.

Each token is whitespace-stripped and yielded on its own. Blank tokens are
dropped.

Examples:
    Basic usage::

        >>> from riko.modules.tokenizer import pipe
        >>>
        >>> next(pipe({"content": "Once,twice,thrice"}))
        {'content': 'Once'}

Attributes:
    TOKEN_KEY: The field each token is assigned to when ``conf`` supplies none.
    OPTS: Processor decoration options.
    DEFAULTS: Default processor configuration.

"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from riko.base._logging import get_logger
from riko.types._enums import BasicCastType

from ._decorators import processor

if TYPE_CHECKING:
    from collections.abc import Iterator
    from logging import Logger

    from riko.coercion._configs import TokenizerObjconf
    from riko.types._options import DecorationOptions, Defaults

logger: Logger = get_logger(__name__)

TOKEN_KEY = "content"  # noqa: S105
OPTS: DecorationOptions = {"ftype": BasicCastType.TEXT, "field": "content"}

DEFAULTS: Defaults = {
    "delimiter": ",",
    "dedupe": False,
    "sort": False,
    "token_key": TOKEN_KEY,
}


def parser(
    content: str, extraction: object, objconf: TokenizerObjconf, **kwargs: object
) -> Iterator[dict[str, str]]:
    """
    Splits ``content`` on the configured delimiter and drops blank tokens.

    Args:
        content: The string to split.

        extraction: The extracted conf value. Unused.

        objconf: The module configuration: `delimiter`, `dedupe`, `sort` and
            `token_key`.

    Returns:
        The tokens, each wrapped in a dict.

    Examples:
        >>> from meza.fntools import Objectify
        >>>
        >>> objconf = Objectify({"delimiter": "//", "token_key": "token"})
        >>> next(parser("Once//twice//thrice//no more", None, objconf))
        {'token': 'Once'}

    """
    stripped = map(str.strip, content.split(objconf.delimiter))
    splits = [token for token in stripped if token != ""]
    deduped = dict.fromkeys(splits) if objconf.dedupe else splits
    chunks = sorted(deduped, key=str.lower) if objconf.sort else deduped
    token_key = TOKEN_KEY if objconf.token_key is None else objconf.token_key
    return ({token_key: chunk} for chunk in chunks)


@processor(DEFAULTS, is_async=True, **OPTS)
def async_pipe(*args: Any, **kwargs: object) -> Iterator[dict[str, str]]:
    """
    Asynchronously splits a string into tokens.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            delimiter (str): Where to split the string (default: ",").

            dedupe (bool): Whether to drop repeated tokens (default: False).

            sort (bool): Whether to sort the tokens, ignoring case
                (default: False).

            token_key (str): Field each token is assigned to
                (default: "content").

        context (Context): the run environment

    Keyword Args:
        field (str): Item field to split (default: "content").

        assign (str): Field the tokens are nested under. Ignored when ``emit``
            is True (default: "tokenizer").

        emit (bool): Whether to emit each token directly rather than nest them.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<token>`` when ``emit`` is True (default)
        - ``{<assign>: <token>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<token>, ...]}`` when ``emit`` is False
          and item is given

    Notes:
        Empty tokens are dropped, and ``dedupe`` keeps the first occurrence of
        each, so the input order survives. A field the item lacks yields nothing.

    Examples:
        >>> from riko import run
        >>>
        >>> run(anext, async_pipe({"content": "Once,twice,thrice"}))
        {'content': 'Once'}

    """
    return parser(*args, **kwargs)


@processor(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Iterator[dict[str, str]]:
    """
    Splits a string into tokens.

    Both iterator and iterable sources are mapped over. See the FAQ's "How does a
    processor map over items?".

    Args:
        item (Item | Items): The entry, or stream of entries, to process.

        conf (dict): The module configuration.

            delimiter (str): Where to split the string (default: ",").

            dedupe (bool): Whether to drop repeated tokens (default: False).

            sort (bool): Whether to sort the tokens, ignoring case
                (default: False).

            token_key (str): Field each token is assigned to
                (default: "content").

        context (Context): the run environment

    Keyword Args:
        field (str): Item field to split (default: "content").

        assign (str): Field the tokens are nested under. Ignored when ``emit``
            is True (default: "tokenizer").

        emit (bool): Whether to emit each token directly rather than nest them.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<token>`` when ``emit`` is True (default)
        - ``{<assign>: <token>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<token>, ...]}`` when ``emit`` is False
          and item is given

    Notes:
        Empty tokens are dropped, and ``dedupe`` keeps the first occurrence of
        each, so the input order survives. A field the item lacks yields nothing.

    Examples:
        >>> item = {"description": "Once//twice//thrice//no more"}
        >>> conf = {"delimiter": "//", "sort": True}
        >>> kwargs = {"field": "description", "emit": False, "assign": "tokens"}
        >>> next(pipe(item, conf=conf, **kwargs))["tokens"][0]
        {'content': 'no more'}
        >>> kwargs.update({"emit": True})
        >>> conf.update({"token_key": "token"})
        >>> next(pipe(item, conf=conf, **kwargs))
        {'token': 'no more'}
        >>> conf = {"dedupe": True}
        >>> item = {"content": "delta,alpha,delta,bravo,alpha"}
        >>> [t["content"] for t in pipe(item, conf=conf)]
        ['delta', 'alpha', 'bravo']

    """
    return parser(*args, **kwargs)
