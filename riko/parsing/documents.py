# vim: sw=4:ts=4:expandtab
"""
Parses feeds and XML, HTML, and JSON documents.

Attributes:
    XML_PARSER: Hardened lxml parser (entity, DTD, and network access disabled), or
        ``None`` when lxml is unavailable.

"""

from __future__ import annotations

import xml.etree.ElementTree as native_etree  # noqa: N813, S405
from html.parser import HTMLParser
from io import StringIO
from itertools import chain, repeat
from json import dumps, loads
from typing import TYPE_CHECKING
from urllib.parse import urljoin
from xml.etree.ElementTree import Element, ElementTree  # noqa: S405

import feedparser
import html5lib
from typing_extensions import TypeIs

from riko.base._config import STREAMING_THRESHOLD_BYTES
from riko.base._dotdict import DotDict
from riko.base._guards import is_mapping
from riko.base._iterutils import gen_non_null
from riko.base._logging import get_logger
from riko.base._sentinels import MISSING
from riko.coercion._sequences import listize
from riko.io._filelike import is_binary_io_like
from riko.io._sync import Fetch, ReplayReader

try:
    from lxml import etree, html
    from lxml.html import html5parser
except ImportError:
    etree = html = html5parser = None

try:
    import fastfeedparser
except ImportError:
    fastfeedparser = None

try:
    import ijson
except ImportError:
    ijson = None

try:
    import jiter
except ImportError:
    jiter = None

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from logging import Logger
    from xml.etree.ElementTree import Element as nativeElement
    from xml.etree.ElementTree import ElementTree as nativeElementTree

    from lxml.etree import _Element as lxmlElement  # pyright: ignore[reportPrivateUsage]
    from lxml.etree import _ElementTree as lxmlElementTree  # pyright: ignore[reportPrivateUsage]

    from riko.io._filelike import BinaryIOLike, FileLike
    from riko.types._rss import ParsedFeed
    from riko.types._scalars import AnyStr
    from riko.types._streams import Item, Stream
    from riko.types._values import RikoDict, Stringy, StringyDict

if etree is None:
    IS_LXML: bool = False
    XML_PARSER = None
else:
    IS_LXML = True
    XML_PARSER = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )

if ijson is None:
    HAS_NATIVE_IJSON = False
else:
    HAS_NATIVE_IJSON = getattr(ijson, "backend", "python") != "python"

IS_FASTFEEDPARSER: bool = fastfeedparser is not None

logger: Logger = get_logger(__name__)
logger.debug(f"{IS_LXML=}")
logger.debug(f"{IS_FASTFEEDPARSER=}")


type AnyElementTree = (
    nativeElementTree | lxmlElementTree | nativeElementTree[nativeElement[str]]
)

type AnyElement = nativeElement | lxmlElement
type JsonEvent = tuple[str, str, object]


def _is_type_match(typ: str, token: str) -> bool:
    """
    Checks whether a link's MIME type is ``token`` or has ``token`` as its subtype.

    Examples:
        >>> _is_type_match("application/rss+xml", "rss+xml")
        True
        >>> _is_type_match("application/opensearchdescription+xml", "xml")
        False

    """
    return typ == token or typ.endswith(f"/{token}")


class LinkParser(HTMLParser):
    """
    Collects HTML tags with an ``href`` that match a set of link types.

    Each matching tag becomes an entry holding its attributes plus ``link`` (the
    resolved ``href``) and ``tag``. With no link types, every tag with an ``href``
    matches.

    Keyword Args:
        strict: Whether only the ``type`` attribute decides a match. When False, an
            ``href`` ending in an accepted type also matches.

        link_type: The accepted link types, in preference order.

        base_url: The URL that relative ``href`` values resolve against. Without it,
            links stay as written.

    Examples:
        >>> parser = LinkParser(link_type="rss+xml", base_url="https://example.com/")
        >>> parser.feed('<link type="application/rss+xml" href="/feed.xml">')
        >>> [entry["link"] for entry in parser.entry]
        ['https://example.com/feed.xml']

    """

    strict: bool
    link_type: tuple[str, ...]
    base_url: str | None
    entry: Iterator[Mapping[str, str | None]]
    data: StringIO

    def __init__(
        self,
        *args: object,
        strict: bool = True,
        link_type: str | Iterable[str] | None = None,
        base_url: str | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.strict = strict
        self.base_url = base_url

        if isinstance(link_type, str):
            self.link_type = (link_type,)
        elif link_type is None:
            self.link_type = ()
        else:
            self.link_type = tuple(link_type)

    def keyfunc(self, entry: Item) -> int:
        """
        Ranks an entry by the position of its type among the accepted link types.

        Args:
            entry: A collected link entry.

        Returns:
            The index of the first accepted type the entry matches, or the number of
            accepted types when it matches none, so unmatched entries sort last.

        Examples:
            >>> parser = LinkParser(link_type=("atom+xml", "rss+xml"))
            >>> parser.keyfunc({"type": "application/rss+xml"})
            1
            >>> parser.keyfunc({"type": "text/html"})
            2

        """
        count = len(self.link_type)
        enumerated = enumerate(self.link_type)
        type_ = str(entry.get("type", ""))
        pos = (i for i, t in enumerated if _is_type_match(type_, t))
        return next(pos, count)

    def reset(self) -> None:
        """Discards the collected entries and text along with the parser state."""
        HTMLParser.reset(self)
        self.entry = iter(())
        self.data = StringIO()

    def handle_starttag(
        self, tag: str, attrs: Sequence[tuple[str, str | None]]
    ) -> None:
        """
        Collects a start tag as an entry when its link matches.

        Args:
            tag: The tag name.
            attrs: The tag's attributes as name/value pairs.

        """
        entry = dict(attrs)
        link = entry.get("href")
        type_ = entry.get("type") or ""
        type_match = any(map(_is_type_match, repeat(type_), self.link_type))

        if link and not self.strict:
            type_match = type_match or any(map(link.endswith, self.link_type))

        if link and self.base_url is not None:
            link = urljoin(self.base_url, link)

        if link and (type_match or not self.link_type):
            entry["link"] = link
            entry["tag"] = tag
            self.entry = chain(self.entry, [entry])

    def handle_data(self, data: str) -> None:
        """
        Writes a line of text.

        Args:
            data: The text between tags.

        """
        self.data.write(f"{data}\n")


def parse_feed(source: AnyStr | FileLike) -> ParsedFeed:
    """
    Parses an RSS or Atom feed with whichever feed parser is installed.

    Args:
        source: The feed document, or an open file to read it from.

    Returns:
        The parsed feed: its ``entries`` plus feed-level keys such as ``bozo``.

    Examples:
        >>> content = (
        ...     b"<rss version='2.0'><channel><title>Example</title>"
        ...     b"<item><title>First</title></item></channel></rss>"
        ... )
        >>> parse_feed(content)["entries"][0]["title"]
        'First'

    """
    if fastfeedparser is None:
        parsed = feedparser.parse(source)
    else:
        data = source if isinstance(source, (str, bytes)) else source.read()
        parsed = fastfeedparser.parse(data)

    return parsed


def get_text(html: str) -> str:
    """
    Gets the text of ``html``, one line per node, with character references decoded.

    Examples:
        >>> get_text("<p>Hello</p><p>world</p>")
        'Hello\\nworld\\n'

    """
    parser = LinkParser()
    parser.feed(html)
    parser.close()
    return parser.data.getvalue()


def get_namespace(tree: AnyElementTree | AnyElement) -> str | None:
    """
    Extracts the XML namespace URI from an element's tag.

    Args:
        tree: An element whose tag may contain a Clark-notation namespace, e.g.
            ``{http://example.com/ns}root``.

    Returns:
        The namespace URI, or ``None`` if the tag has no namespace.

    Examples:
        >>> from xml.etree.ElementTree import fromstring
        >>>
        >>> tree = fromstring('<root xmlns="http://example.com/ns"/>')
        >>> get_namespace(tree)
        'http://example.com/ns'
        >>> get_namespace(fromstring('<root/>'))

    """
    tag = str(getattr(tree, "tag", None) or "")

    if "{" in tag and "}" in tag:
        namespace = tag[tag.find("{") + 1 : tag.find("}")]
    else:
        namespace = None

    return namespace


def get_xpath_pos(tree: AnyElementTree | AnyElement, pos: int, *tags: str) -> int:
    """
    Adjusts ``pos`` when ``tree`` IS the element at ``tags[pos]``.

    Descendant-search methods such as ``findall`` and ``getElementsByTagName`` do not
    match the element itself. Increments the position when the root element is already
    the one described at that level of the path. Strips namespace prefixes (Clark
    notation ``{uri}localname``) before the comparison.

    Args:
        tree: The root element to inspect.
        pos: Current position in ``tags``.
        tags: Ordered tag names derived from the XPath expression.

    Returns:
        ``pos + 1`` if the local tag of ``tree`` equals ``tags[pos]``, otherwise ``pos``
        unchanged.

    Examples:
        >>> from xml.etree.ElementTree import fromstring
        >>>
        >>> rss = fromstring('<rss/>')
        >>> get_xpath_pos(rss, 0, 'rss', 'channel', 'item')
        1
        >>> get_xpath_pos(rss, 1, 'rss', 'channel', 'item')
        1
        >>> channel = fromstring('<channel/>')
        >>> get_xpath_pos(channel, 1, 'rss', 'channel', 'item')
        2
        >>> ns_rss = fromstring('<rss xmlns="http://purl.org/rss/1.0/"/>')
        >>> get_xpath_pos(ns_rss, 0, 'rss', 'channel')
        1

    """
    tag = getattr(tree, "tag", None) or ""

    if not isinstance(tag, str):
        tag = str(tag)

    tree_local = tag.split("}")[-1] if "}" in tag else tag

    if tags and pos < len(tags) and tree_local == tags[pos]:
        pos += 1

    return pos


def xpath(
    tree: AnyElementTree | AnyElement,
    path: str = "/",
    pos: int | None = None,
    namespace: str | None = None,
    ns_prefix: str = "ns",
) -> Iterator[AnyElement]:
    """
    Emits elements matching ``path`` from ``tree`` across multiple XML backends.

    Three backends are tried in order:

    1. **lxml** — ``tree.xpath(...)`` with an optional namespace mapping.
    2. **ElementTree** — ``tree.findall(".//...")`` (stdlib fallback).

    When ``pos`` is ``None`` (the default) the function calls
    :func:`get_xpath_pos` to detect whether ``tree`` is already the element at
    the first level of ``path``, incrementing ``pos`` automatically so
    descendant searches start at the correct level.

    Args:
        tree: The root element to search.

    Keyword Args:
        path: An XPath-like expression. A leading ``/`` indicates an absolute
            path (sets initial ``pos`` to 1).

        pos: Starting index into the tag list. ``None`` triggers automatic
            detection via :func:`get_xpath_pos`.

        namespace: Namespace URI for prefixed searches. Auto-detected from
            ``tree`` when ``None``.

        ns_prefix: Prefix token used in namespace-qualified path segments.

    Yields:
        AnyElement: Each matched element.

    Examples:
        >>> from xml.etree.ElementTree import fromstring
        >>>
        >>> xml = '<rss><channel><item>a</item><item>b</item></channel></rss>'
        >>> tree = fromstring(xml)

        # Absolute path from the rss root
        >>> [el.text for el in xpath(tree, '/rss/channel/item')]
        ['a', 'b']

        # Relative path when tree is the channel element
        >>> channel = tree.find('channel')
        >>> [el.text for el in xpath(channel, 'item')]
        ['a', 'b']

        # Relative path when tree is the top-level tag in the path
        >>> [el.text for el in xpath(tree, 'rss/channel/item')]
        ['a', 'b']

        # With a namespace
        >>> NS = 'http://purl.org/rss/1.0/'
        >>> xml_ns = f'<rss xmlns="{NS}"><channel><item>x</item></channel></rss>'
        >>> tree_ns = fromstring(xml_ns)
        >>> [el.text for el in xpath(tree_ns, '/rss/channel/item')]
        ['x']

    """
    namespace = namespace or get_namespace(tree) or ""
    auto_pos = pos is None

    if auto_pos:
        pos = 1 if path.startswith("/") else 0

    stripped = path.strip("/")
    tags = stripped.split("/") if stripped else []

    if auto_pos:
        pos = get_xpath_pos(tree, pos, *tags)

    namespaces = {ns_prefix: namespace}
    ns_path = "/".join(f"{ns_prefix}:{tag}" for tag in tags[pos:]) if namespace else ""

    if isinstance(tree, (ElementTree, Element)):
        if namespace:
            elements = tree.findall(f".//{ns_path}", namespaces=namespaces)
        else:
            elements = tree.findall(".//" + "/".join(tags[pos:]))
    elif namespace:
        elements = tree.xpath(ns_path, namespaces=namespaces)
    else:
        elements = tree.xpath(path)

    yield from elements


def xml2etree(
    f: str | FileLike, xml: bool = True, html5: bool = False
) -> AnyElementTree:
    """
    Parse XML or HTML into an ``ElementTree``.

    External XML disables entity resolution, DTD loading, and network access to
    guard against XXE and entity-expansion attacks.

    Examples:
        >>> from io import StringIO
        >>>
        >>> xml2etree(StringIO('<r>hi</r>')).getroot().text
        'hi'

    """
    if xml and etree is not None:
        element_tree = etree.parse(f, XML_PARSER)
    elif xml:
        element_tree = native_etree.parse(f)  # noqa: S314
    elif html5 and html5parser is not None:
        element_tree = html5parser.parse(f)
    elif html is not None:
        element_tree = html.parse(f)
    else:
        if html5:
            logger.warning("lxml parser not found. Using html5lib instead.")

        element_tree = ElementTree(html5lib.parse(f))

    return element_tree


def _get_value(
    i: StringyDict,
    value: Stringy | None = None,
    tag: str = "content",
    append: bool = True,
    strip: bool = False,
) -> StringyDict:
    content: Stringy = i.get(tag, "")

    if value and isinstance(value, str) and strip:
        value = value.strip()

    if content and value and append:
        content = list(listize(content))
        content.append(value)
    elif content and value and isinstance(content, str) and isinstance(value, str):
        content = f"{content}{value}"
    elif content and value:
        msg = f"got non-string content or value: ({type(content)=}), ({type(value)=})"
        msg += " Try again setting append=True."
        logger.warning(msg)
    elif value:
        content = value

    return {tag: content} if content else {}


def _get_child_value(child: AnyElement) -> Stringy:
    converted = element2dict(child)
    leaf = converted.get("content")

    if child.text and isinstance(leaf, str) and set(converted) == {"content"}:
        result: Stringy = leaf
    else:
        result = converted

    return result


def element2dict(element: AnyElement) -> StringyDict:
    """
    Converts an element tree into a dict imitating how Yahoo Pipes does it.

    Examples:
        >>> from xml.etree.ElementTree import fromstring
        >>> element2dict(fromstring("<a><b>hi</b></a>"))
        {'b': 'hi'}
        >>> element2dict(fromstring("<a>hi</a>"))
        {'content': 'hi'}

    """
    i: StringyDict = dict(element.items())
    content = _get_value(i, element.text, strip=True)
    i.update(content)

    for child in element:
        tag = str(child.tag).split("}", 1)[-1]
        content = _get_value(i, _get_child_value(child), tag)
        i.update(content)

    return i


def _is_json_records(value: object) -> TypeIs[RikoDict | list[RikoDict | None] | str]:
    return is_mapping(value) or isinstance(value, (list, str))


def _gen_json_records(value: object, path: str) -> Stream:
    """
    Generates the records a parsed JSON value holds.

    A missing ``path``, a number, a boolean, and ``null`` logs a warning and yields
    nothing.

    Examples:
        >>> list(_gen_json_records([{"a": 1}, None], ""))
        [{'a': 1}]
        >>> list(_gen_json_records(5, "a.b"))
        []

    """
    if _is_json_records(value):
        yield from any2dict(value, ext=None)
    elif value is MISSING:
        logger.warning(f"the JSON document has no value at {path!r}")
    else:
        location = f"value at {path!r}" if path else "document"
        logger.warning(f"the JSON {location} is the scalar {dumps(value)}, not records")


def _get_ijson_source(content: FileLike | str) -> BinaryIOLike | None:
    """
    Gets the binary stream to parse incrementally, or ``None`` to parse in memory.

    A ``Fetch`` is read through its file. A stream that cannot seek always streams. One
    that can streams when at least ``STREAMING_THRESHOLD_BYTES`` bytes remain.
    """
    stream = content.file if isinstance(content, Fetch) else content
    source = None

    if HAS_NATIVE_IJSON and is_binary_io_like(stream):
        if stream.seekable():
            start = stream.tell()
            size = stream.seek(0, 2) - start
            stream.seek(start)
            source = stream if size >= STREAMING_THRESHOLD_BYTES else None
        else:
            source = stream

    return source


def _gen_streamed_records(source: BinaryIOLike, path: str) -> Stream:
    """
    Streams the items of the JSON value at ``path`` without loading the document.

    Keys match case-insensitively, the way ``DotDict`` paths do.
    """
    if ijson is None:
        raise ImportError("ijson is required for streamed JSON parsing")

    keys = path.casefold().split(".") if path else []
    matched: list[str] = []
    found: JsonEvent = "", "", MISSING

    with ReplayReader(source) as reader:
        try:
            for event in ijson.parse(reader, use_float=True):
                if len(matched) == len(keys):
                    found = event
                    break

                event_prefix, event_kind, event_value = event
                expected = keys[len(matched)]
                joined = ".".join(matched)
                is_key = event_kind == "map_key" and event_prefix == joined

                if is_key and str(event_value).casefold() == expected:
                    matched.append(str(event_value))

            prefix, kind, value = found

            if kind in {"start_array", "start_map"}:
                reader.replay()

                if kind == "start_array":
                    prefix = f"{prefix}.item" if prefix else "item"

                items = ijson.items(reader, prefix, use_float=True)
                yield from gen_non_null(items)
            else:
                yield from _gen_json_records(value, path)
        except ijson.JSONError as e:
            logger.error(e)


def _get_json_value(document: object, path: str) -> object:
    if not path:
        value = document
    elif is_mapping(document):
        value = DotDict(document).get(path, MISSING)
    else:
        value = MISSING

    return value


def _gen_markup_records(
    content: FileLike | str, ext: str, html5: bool, path: str
) -> Stream:
    """Parses an XML or HTML document into one item per element at ``path``."""
    if ext == "xml":
        root = xml2etree(content, xml=True, html5=html5).getroot()
    else:
        root = xml2etree(content, xml=False, html5=html5).getroot()

    if path and root is not None:
        replaced = "/".join(path.split("."))

        for element in xpath(root, replaced):
            yield element2dict(element)
    elif root is not None:
        yield element2dict(root)


def _parse_json_document(content: FileLike | str) -> object:
    """
    Parses JSON text or a JSON file.

    Marks malformed values as ``MISSING``, and logs.

    With ``jiter`` (the ``perf`` extra), UTF-8 JSON parses faster. Falls back to the
    standard library parser for anything ``jiter`` rejects, e.g., a byte order mark,
    deep nesting, etc.
    """
    try:
        text = content if isinstance(content, str) else content.read()

        if jiter is None:
            document = loads(text)
        else:
            json = text.encode() if isinstance(text, str) else text

            try:
                document = jiter.from_json(json)
            except ValueError:
                document = loads(text)
    except ValueError as e:
        logger.error(e)
        document = MISSING

    return document


def any2dict(  # noqa: C901
    content: FileLike | RikoDict | list[RikoDict | None] | str,
    ext: str | None = "xml",
    html5: bool = False,
    path: str | None = None,
) -> Stream:
    """
    Emits items parsed from ``content`` (XML/HTML/JSON, mapping, or list).

    ``path`` locates the list of items within a parsed document.

    """
    path = path or ""

    if isinstance(content, DotDict):
        yield content.asdict()
    elif is_mapping(content):
        yield content
    elif isinstance(content, list):
        yield from gen_non_null(content)
    elif ext and ext in {"xml", "html"}:
        yield from _gen_markup_records(content, ext, html5, path)
    elif ext == "json" and (source := _get_ijson_source(content)) is not None:
        yield from _gen_streamed_records(source, path)
    elif ext == "json":
        if (document := _parse_json_document(content)) is not MISSING:
            yield from _gen_json_records(_get_json_value(document, path), path)
    elif ext:
        raise TypeError(f"Invalid file type: '{ext}'")
    elif isinstance(content, str):
        yield {"content": content}
    else:
        raise TypeError("No file type provided!")
