# vim: sw=4:ts=4:expandtab
"""
Fetches tabular data and yields rows.

The source format is selected from the url's extension.

Examples:
    Basic usage::

        >>> from riko import get_path
        >>> from riko.modules.fetchtable import pipe
        >>>
        >>> url = get_path("spreadsheet.csv")
        >>> next(pipe(conf={"url": url}))["mileage"]
        '7213'

Attributes:
    OPTS: Processor decoration options.
    DEFAULTS: Default processor configuration.

"""

from __future__ import annotations

import typing
from os.path import splitext
from typing import TYPE_CHECKING, Any

from meza.io import read

from riko.base._config import ENCODING
from riko.base._iterutils import auto_close
from riko.base._logging import get_logger
from riko.base._require_guards import require_conf_key
from riko.coercion.cast import SourceOpts
from riko.io._async import async_url_open
from riko.io._sync import Fetch, gen_rows, seekable

from ._decorators import processor

if TYPE_CHECKING:
    from logging import Logger

    from riko.coercion._configs import FetchTableObjconf
    from riko.types._options import DecorationOptions, Defaults
    from riko.types._streams import Item, Stream

logger: Logger = get_logger(__name__)

OPTS: DecorationOptions = SourceOpts

DEFAULTS: Defaults = {
    "delimiter": ",",
    "quotechar": '"',
    "encoding": ENCODING,
    "skip_rows": 0,
    "sanitize": True,
    "dedupe": True,
    "col_names": None,
    "has_header": True,
}


async def async_parser(
    _: Item, extraction: object, objconf: FetchTableObjconf, **kwargs: object
) -> Stream:
    """
    Asynchronously reads the table into a stream of rows.

    Args:
        _: The item. Unused.
        extraction: The extracted conf value. Unused.
        objconf: The module configuration: `url`, `user_agent`, and the table options.

    Returns:
        Rows keyed by column name. The source closes when the stream is exhausted.

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path, run
        >>> from riko.base._config import ENCODING
        >>> from meza.fntools import Objectify
        >>>
        >>> async def main():
        ...     url = get_path("spreadsheet.csv")
        ...     conf = {
        ...         "url": url, "sanitize": True, "skip_rows": 0,
        ...         "encoding": ENCODING}
        ...     objconf = Objectify(conf)
        ...     result = await async_parser(None, None, objconf, stream={})
        ...     print(next(result)["mileage"])
        >>>
        >>> run(main)
        7213

    """
    url: str = require_conf_key(objconf, "url", "fetchtable", strict=True)
    r = await async_url_open(
        url, encoding=objconf.encoding, user_agent=objconf.user_agent
    )
    first_row, custom_header = objconf.skip_rows, objconf.col_names
    renamed = {"first_row": first_row, "custom_header": custom_header}
    source = r if objconf.has_header else seekable(r, encoding=objconf.encoding)
    rkwargs = {**objconf, **renamed}
    ext = splitext(url)[1]
    content = gen_rows(typing.cast("Stream", read(source, ext, **rkwargs)))  # noqa: TID251
    return auto_close(content, source, r)


def parser(
    _: Item, extraction: object, objconf: FetchTableObjconf, **kwargs: object
) -> Stream:
    """
    Reads the table into a stream of rows.

    Args:
        _: The item. Unused.
        extraction: The extracted conf value. Unused.
        objconf: The module configuration: `url`, `user_agent`, and the table options.

    Returns:
        Rows keyed by column name. The source closes when the stream is exhausted.

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path
        >>> from riko.base._config import ENCODING
        >>> from meza.fntools import Objectify
        >>>
        >>> url = get_path("spreadsheet.csv")
        >>> conf = {
        ...     "url": url, "sanitize": True, "skip_rows": 0,
        ...     "encoding": ENCODING}
        >>> objconf = Objectify(conf)
        >>> result = parser(None, None, objconf)
        >>> next(result)["mileage"]
        '7213'

    """
    url: str = require_conf_key(objconf, "url", "fetchtable", strict=True)
    first_row, custom_header = objconf.skip_rows, objconf.col_names
    renamed = {"first_row": first_row, "custom_header": custom_header}
    f = Fetch(url, encoding=objconf.encoding, user_agent=objconf.user_agent)
    source = f if objconf.has_header else seekable(f, encoding=objconf.encoding)
    rkwargs = {**objconf, **renamed}
    ext = splitext(url)[1]
    content = gen_rows(typing.cast("Stream", read(source, ext, **rkwargs)))  # noqa: TID251
    return auto_close(content, source, f)


@processor(DEFAULTS, is_async=True, **OPTS)
async def async_pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Asynchronously fetches tabular data and yields rows.

    Args:
        item (Item | Items): The entry, or stream of entries. Unused.

        conf (dict): The module configuration.

            url (str): The file to fetch, local or remote. Its extension selects
                the reader. Required.

            delimiter (str): Field delimiter (default: ",").
            quotechar (str): Quote character (default: '"').
            encoding (str): File encoding (default: "utf-8").

            has_header (bool): Whether the first row names the columns. When
                False the source is buffered so it can be read twice
                (default: True).

            skip_rows (int): Number of rows to drop before the header, zero
                based (default: 0).

            sanitize (bool): Whether to underscorify and lowercase the column
                names (default: True).

            dedupe (bool): Whether to deduplicate repeated column names
                (default: True).

            col_names (list): Column names to use in place of the header row
                (default: None).

            user_agent (str): HTTP ``User-Agent`` to send. ``UserAgent.DESKTOP``,
                ``MOBILE``, or ``RANDOM`` pick a common browser agent of that kind per
                request (default: "riko/<version>").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each row is nested under. Ignored when ``emit`` is
            True (default: "content").

        emit (bool): Whether to emit each row directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<row>`` when ``emit`` is True (default)
        - ``{<assign>: <row>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<row>, ...]}`` when ``emit`` is False and
          item is given

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path, run
        >>>
        >>> url = get_path("spreadsheet.csv")
        >>> stream = async_pipe(conf={"url": url, "sanitize": False})
        >>> run(anext, stream)["MP Air"]
        '21459'

    """
    return await async_parser(*args, **kwargs)


@processor(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Fetches tabular data and yields rows.

    Args:
        item (Item | Items): The entry, or stream of entries. Unused.

        conf (dict): The module configuration.

            url (str): The file to fetch, local or remote. Its extension selects
                the reader. Required.

            delimiter (str): Field delimiter (default: ",").
            quotechar (str): Quote character (default: '"').
            encoding (str): File encoding (default: "utf-8").

            has_header (bool): Whether the first row names the columns. When
                False the source is buffered so it can be read twice
                (default: True).

            skip_rows (int): Number of rows to drop before the header, zero
                based (default: 0).

            sanitize (bool): Whether to underscorify and lowercase the column
                names (default: True).

            dedupe (bool): Whether to deduplicate repeated column names
                (default: True).

            col_names (list): Column names to use in place of the header row
                (default: None).

            user_agent (str): HTTP ``User-Agent`` to send. ``UserAgent.DESKTOP``,
                ``MOBILE``, or ``RANDOM`` pick a common browser agent of that kind per
                request (default: "riko/<version>").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each row is nested under. Ignored when ``emit`` is
            True (default: "content").

        emit (bool): Whether to emit each row directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<row>`` when ``emit`` is True (default)
        - ``{<assign>: <row>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<row>, ...]}`` when ``emit`` is False and
          item is given

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path
        >>>
        >>> url = get_path("spreadsheet.csv")
        >>> next(pipe(conf={"url": url}))["mileage"]
        '7213'

    """
    return parser(*args, **kwargs)
