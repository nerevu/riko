# vim: sw=4:ts=4:expandtab
"""
Fetches an XML or JSON data source and yields records.

Accesses and extracts data from XML and JSON sources on the web, which can then
be converted into an RSS feed or merged with other data in your pipe.

Examples:
    Basic usage::

        >>> from riko import get_path
        >>> from riko.modules.fetchdata import pipe
        >>>
        >>> conf = {"url": get_path("gigs.json"), "path": "value.items"}
        >>> next(pipe(conf=conf))["title"]
        'Business System Analyst'

Attributes:
    OPTS: Processor decoration options.
    DEFAULTS: Default processor configuration.

"""

from __future__ import annotations

import codecs
from os.path import splitext
from typing import TYPE_CHECKING, Any

from riko.base._config import ENCODING
from riko.base._iterutils import auto_close
from riko.base._logging import get_logger
from riko.base._require_guards import require_conf_key
from riko.coercion._sequences import listize
from riko.coercion.cast import SourceOpts
from riko.io._async import async_url_open
from riko.io._sync import Fetch
from riko.parsing.documents import any2dict
from riko.types._options import DecorationOptions, Defaults

from ._decorators import processor

if TYPE_CHECKING:
    from logging import Logger

    from riko.coercion._configs import FetchDataObjconf
    from riko.types._streams import Item, Stream

logger: Logger = get_logger(__name__)

_UTF8_CODECS = frozenset({"utf-8", "utf-8-sig"})
OPTS: DecorationOptions = SourceOpts
DEFAULTS: Defaults = Defaults({"encoding": ENCODING})


def _is_utf8(encoding: str = ENCODING) -> bool:
    """
    Checks whether an encoding names a UTF-8 codec, with or without a BOM.

    Examples:
        >>> _is_utf8("UTF8"), _is_utf8("latin-1"), _is_utf8("no-such-codec")
        (True, False, False)

    """
    try:
        is_utf8 = codecs.lookup(encoding).name in _UTF8_CODECS
    except LookupError:
        is_utf8 = False

    return is_utf8


async def async_parser(
    _: Item, extraction: object, objconf: FetchDataObjconf, **kwargs: object
) -> Stream:
    """
    Asynchronously reads the data source into a stream of records.

    The format is taken from the url's extension, falling back to the fetched
    file's detected type when the url has none.

    Args:
        _: The item. Unused.
        extraction: The extracted conf value. Unused.
        objconf: The module configuration: `url`, `path`, `html5`, and `user_agent`.

    Returns:
        Items at ``path``, or the whole document when ``path`` is empty.

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path, run
        >>> from meza.fntools import Objectify
        >>>
        >>> url = get_path("gigs.json")
        >>> conf = {"url": url, "path": "value.items", "encoding": "utf-8"}
        >>> objconf = Objectify(conf)
        >>> next(run(async_parser, None, None, objconf))["title"]
        'Business System Analyst'

    """
    url: str = require_conf_key(objconf, "url", "fetchdata", strict=True)
    ext = splitext(url)[1].lstrip(".")
    path = ".".join(listize(objconf.path))
    binary = ext == "json" and _is_utf8(objconf.encoding)
    f = await async_url_open(
        url, encoding=objconf.encoding, binary=binary, user_agent=objconf.user_agent
    )
    ext = ext or getattr(f, "ext", None) or ""
    content = any2dict(f, ext, objconf.html5, path=path)
    return auto_close(content, f)


def parser(
    _: Item, extraction: object, objconf: FetchDataObjconf, **kwargs: object
) -> Stream:
    """
    Reads the data source into a stream of records.

    The format is taken from the url's extension, falling back to the fetched
    file's detected type when the url has none.

    Args:
        _: The item. Unused.
        extraction: The extracted conf value. Unused.
        objconf: The module configuration: `url`, `path`, `html5`, and `user_agent`.

    Returns:
        Items at ``path``, or the whole document when ``path`` is empty.

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path
        >>> from meza.fntools import Objectify
        >>>
        >>> url = get_path("gigs.json")
        >>> conf = {"url": url, "path": "value.items", "encoding": "utf-8"}
        >>> objconf = Objectify(conf)
        >>> result = parser(None, None, objconf)
        >>> next(result)["title"]
        'Business System Analyst'

    """
    url: str = require_conf_key(objconf, "url", "fetchdata", strict=True)
    ext = splitext(url)[1].lstrip(".")
    path = ".".join(listize(objconf.path))

    with Fetch(
        url,
        encoding=objconf.encoding,
        binary=(ext == "json" and _is_utf8(objconf.encoding)),
        user_agent=objconf.user_agent,
    ) as f:
        ext = ext or f.ext
        yield from any2dict(f, ext, objconf.html5, path=path)


@processor(DEFAULTS, is_async=True, **OPTS)
async def async_pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Asynchronously fetches an XML or JSON source and yields its records.

    Args:
        item (Item | Items): The entry, or stream of entries. Unused.

        conf (dict): The module configuration.

            url (str): The file to fetch, local or remote. Its extension selects
                the document format. Required.

            path (str | list[str]): Dotted path into the fetched document's records,
                e.g., ``"value.items"`` (default: None). The whole document is returned
                when empty. Keys match case-insensitively. With ``ijson`` (the ``perf``
                extra), a JSON document is streamed when it is
                ``RIKO_STREAMING_THRESHOLD_MIB`` MiB or more. When two keys differ
                only in case, streamed parsing selects the first and in-memory the last.

            html5 (bool): Whether to use the HTML5 parser (default: False).

            encoding (str): File encoding (default: "utf-8").

            user_agent (str): HTTP ``User-Agent`` to send. ``UserAgent.DESKTOP``,
                ``MOBILE``, or ``RANDOM`` pick a common browser agent of that kind per
                request (default: "riko/<version>").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each record is nested under. Ignored when ``emit`` is
            True (default: "content").

        emit (bool): Whether to emit each record directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<record>`` when ``emit`` is True (default)
        - ``{<assign>: <record>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<record>, ...]}`` when ``emit`` is False
          and item is given

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path, run
        >>>
        >>> path = "value.items"
        >>> conf = {"url": get_path("gigs.json"), "path": path}
        >>> stream = async_pipe(conf=conf)
        >>> run(anext, stream)["title"]
        'Business System Analyst'

    """
    return await async_parser(*args, **kwargs)


@processor(DEFAULTS, **OPTS)
def pipe(*args: Any, **kwargs: object) -> Stream:
    """
    Fetches an XML or JSON source and yields its records.

    Args:
        item (Item | Items): The entry, or stream of entries. Unused.

        conf (dict): The module configuration.

            url (str): The file to fetch, local or remote. Its extension selects
                the document format. Required.

            path (str | list[str]): Dotted path into the fetched document's records,
                e.g., ``"value.items"`` (default: None). The whole document is returned
                when empty. Keys match case-insensitively. With ``ijson`` (the ``perf``
                extra), a JSON document is streamed when it is an HTTP response or
                ``RIKO_STREAMING_THRESHOLD_MIB`` MiB or more. When two keys differ
                only in case, streamed parsing selects the first and in-memory the last.

            html5 (bool): Whether to use the HTML5 parser (default: False).

            encoding (str): File encoding (default: "utf-8").

            user_agent (str): HTTP ``User-Agent`` to send. ``UserAgent.DESKTOP``,
                ``MOBILE``, or ``RANDOM`` pick a common browser agent of that kind per
                request (default: "riko/<version>").

        context (Context): the run environment

    Keyword Args:
        assign (str): Field each record is nested under. Ignored when ``emit`` is
            True (default: "content").

        emit (bool): Whether to emit each record directly rather than assign it.
            Overrides ``assign`` (default: True).

    Yields:
        - ``<record>`` when ``emit`` is True (default)
        - ``{<assign>: <record>}`` when ``emit`` is False and no item given
        - one merged ``{Item, <assign>: [<record>, ...]}`` when ``emit`` is False
          and item is given

    Raises:
        TypeError: If ``conf`` has no ``url`` key.

    Examples:
        >>> from riko import get_path
        >>>
        >>> conf = {"url": get_path("gigs.json"), "path": "value.items"}
        >>> next(pipe(conf=conf))["title"]
        'Business System Analyst'
        >>> path = "appointment"
        >>> conf = {"url": get_path("places.xml"), "path": path}
        >>> next(pipe(conf=conf))["subject"]
        'Bring pizza home'
        >>> conf = {"url": get_path("places.xml"), "path": ""}
        >>> next(pipe(conf=conf))["reminder"]
        '15'
        >>> conf = {"url": get_path("schools.xml"), "path": "data.row"}
        >>> next(pipe(conf=conf))["district_name"]
        'Turkana'

    """
    return parser(*args, **kwargs)
