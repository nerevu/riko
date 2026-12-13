# vim: sw=4:ts=4:expandtab
"""Provides public tests for the fetch source modules."""

from __future__ import annotations

import gc
import sqlite3
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from riko.bado.itertools import alist
from riko.base._exceptions import InvalidPipelineError
from riko.base._paths import get_path
from riko.modules import fetchdata
from riko.modules.fetchdata import async_pipe as async_fetchdata_pipe
from riko.modules.fetchdata import pipe as fetchdata_pipe
from riko.modules.fetchtext import async_pipe as async_fetchtext_pipe
from riko.modules.fetchtext import pipe as fetchtext_pipe
from riko.modules.xpathfetchpage import pipe as xpathfetchpage
from riko.runtime._pipeline import Pipeline
from riko.types.modules import (
    Conf,
    ConfArg,
    CsvConf,
    ExchangeRateConf,
    FeedAutoDiscoveryConf,
    FetchConf,
    FetchDataConf,
    FetchDataRawConf,
    FetchPageConf,
    FetchSiteFeedConf,
    FetchTableConf,
    FetchTextConf,
    XpathFetchPageConf,
)
from tests import async_test, get_values
from tests._loopback import loopback_url

if TYPE_CHECKING:
    from pathlib import Path

_FEED_URL = "FEED_URL"
_CSV = "a,b\n1,2\n"
_HTML = "<html><head><title>T</title></head><body><p>A</p></body></html>"
_FX = '{"rates": {"USD": 1, "GBP": 0.5}}'
_RSS = "<rss version='2.0'><channel><item><title>A</title></item></channel></rss>"
_LINK = f'<link rel="alternate" type="application/rss+xml" href="{_FEED_URL}">'
_SITE = f"<html><head>{_LINK}</head></html>"

_FEEDS_PAGE = (
    '<link type="application/rss+xml" href="http://x/rss">'
    '<link type="application/atom+xml" href="http://x/atom">'
)

FETCH_MODULES = [
    "fetch",
    "fetchdata",
    "fetchpage",
    "fetchsitefeed",
    "fetchtable",
    "fetchtext",
]

MISSING_URL = "file:///nonexistent.xml"
USER_AGENT = "custom/1.0"
JSON = b'{"items": [{"title": "A"}, {"title": "B"}]}'
XML = b"<root><items><title>A</title></items><items><title>B</title></items></root>"


@contextmanager
def _served_conf(
    body: str | bytes, path: str, build: Callable[[str], Conf], seen: list[str]
) -> Generator[Conf]:
    """Serves ``body`` (and a feed it links to) and yields a module conf for it."""
    with loopback_url(_RSS, path="linked.xml", seen=seen) as feed_url:
        page = body.replace(_FEED_URL, feed_url) if isinstance(body, str) else body

        with loopback_url(page, path=path, seen=seen) as url:
            yield build(url)


USER_AGENT_MODULES = [
    pytest.param(
        "csv",
        _CSV,
        "data.csv",
        lambda url: CsvConf(url=url, user_agent=USER_AGENT),
        id="csv",
    ),
    pytest.param(
        "exchangerate",
        _FX,
        "fx.json",
        lambda url: ExchangeRateConf(url=url, memoize=False, user_agent=USER_AGENT),
        id="exchangerate",
    ),
    pytest.param(
        "feedautodiscovery",
        _SITE,
        "site.html",
        lambda url: FeedAutoDiscoveryConf(url=url, user_agent=USER_AGENT),
        id="feedautodiscovery",
    ),
    pytest.param(
        "fetch",
        _RSS,
        "feed.xml",
        lambda url: FetchConf(url=url, user_agent=USER_AGENT),
        id="fetch",
    ),
    pytest.param(
        "fetchdata",
        JSON,
        "data.json",
        lambda url: FetchDataConf(url=url, path="items", user_agent=USER_AGENT),
        id="fetchdata",
    ),
    pytest.param(
        "fetchpage",
        _HTML,
        "page.html",
        lambda url: FetchPageConf(url=url, user_agent=USER_AGENT),
        id="fetchpage",
    ),
    pytest.param(
        "fetchsitefeed",
        _SITE,
        "site.html",
        lambda url: FetchSiteFeedConf(url=url, user_agent=USER_AGENT),
        id="fetchsitefeed",
    ),
    pytest.param(
        "fetchtable",
        _CSV,
        "data.csv",
        lambda url: FetchTableConf(url=url, user_agent=USER_AGENT),
        id="fetchtable",
    ),
    pytest.param(
        "fetchtext",
        "line\n",
        "data.txt",
        lambda url: FetchTextConf(url=url, user_agent=USER_AGENT),
        id="fetchtext",
    ),
    pytest.param(
        "xpathfetchpage",
        _HTML,
        "p.html",
        lambda url: XpathFetchPageConf(url=url, xpath="//p", user_agent=USER_AGENT),
        id="xpathfetchpage",
    ),
]


URL_GUARDED_MODULES = [
    param for param in USER_AGENT_MODULES if param.id != "exchangerate"
]


class TestFetchModules:
    @pytest.mark.simulated_network
    @pytest.mark.parametrize(("name", "body", "path", "build"), USER_AGENT_MODULES)
    def test_the_configured_user_agent_is_sent(self, name, body, path, build):
        seen: list[str] = []

        with _served_conf(body, path, build, seen) as served:
            pipeline = Pipeline.from_module(name, conf=served)
            assert list(pipeline([{"content": "GBP"}]))

        assert set(seen) == {USER_AGENT}

    @pytest.mark.simulated_network
    @pytest.mark.parametrize(("name", "body", "path", "build"), USER_AGENT_MODULES)
    @async_test
    async def test_the_configured_user_agent_is_sent_asynchronously(
        self, name, body, path, build
    ):
        seen: list[str] = []

        with _served_conf(body, path, build, seen) as served:
            pipeline = Pipeline.from_module(name, conf=served)
            assert await alist(pipeline([{"content": "GBP"}]))

        assert set(seen) == {USER_AGENT}

    @async_test
    async def test_async_fetchpage_decodes_with_the_configured_encoding(self, tmp_path):
        """An async read honors ``encoding`` as the sync read does (latin-1 page)."""
        path = tmp_path / "latin1.html"
        path.write_bytes("<title>café</title>".encode("latin-1"))
        conf = FetchPageConf(
            {
                "url": str(path),
                "start": "<title>",
                "end": "</title>",
                "encoding": "latin-1",
            }
        )
        pipeline = Pipeline.from_module("fetchpage", conf=conf)
        assert list(pipeline) == await alist(pipeline) == ["café"]

    @pytest.mark.parametrize(("name", "body", "path", "build"), URL_GUARDED_MODULES)
    def test_an_empty_url_names_the_conf_key(self, name, body, path, build):
        pipeline = Pipeline.from_module(name, conf=build(""))

        with pytest.raises(TypeError, match="requires the 'url' conf key"):
            list(pipeline)

    @pytest.mark.parametrize(("name", "body", "path", "build"), URL_GUARDED_MODULES)
    @async_test
    async def test_an_empty_url_names_the_conf_key_asynchronously(
        self, name, body, path, build
    ):
        pipeline = Pipeline.from_module(name, conf=build(""))

        with pytest.raises(TypeError, match="requires the 'url' conf key"):
            await alist(pipeline)

    @pytest.mark.simulated_network
    @async_test
    async def test_an_error_page_raises_asynchronously(self):
        """A 404 page's title is an error, not an item, as in the sync run."""
        httpx = pytest.importorskip("httpx")
        body = b"<title>Not Found</title>"

        with loopback_url(body, status=404, path="missing.html") as url:
            conf = FetchPageConf({"url": url, "start": "<title>", "end": "</title>"})
            pipeline = Pipeline.from_module("fetchpage", conf=conf)

            with pytest.raises(httpx.HTTPStatusError):
                await alist(pipeline)

    def test_a_direct_call_rejects_an_unresolved_input_reference(self):
        conf = FetchDataRawConf(url=ConfArg(type="url", value={"input": "u"}))

        with pytest.raises(InvalidPipelineError, match="unresolved input reference"):
            next(fetchdata_pipe(conf=conf))

    @pytest.mark.parametrize("name", FETCH_MODULES)
    def test_an_unopenable_url_raises(self, name):
        pipeline = Pipeline.from_module(name, conf={"url": MISSING_URL})

        with pytest.raises(OSError, match="No such file"):
            list(pipeline)

    @pytest.mark.parametrize("name", FETCH_MODULES)
    @async_test
    async def test_an_unopenable_url_raises_asynchronously(self, name):
        pipeline = Pipeline.from_module(name, conf={"url": MISSING_URL})

        with pytest.raises(OSError, match="No such file"):
            await alist(pipeline)


async def _titles(conf):
    stream = async_fetchdata_pipe(conf=conf)
    return [item.get("title") async for item in stream]


class TestFetchdata:
    """``fetchdata`` infers the parser for extensionless URLs and local documents."""

    @pytest.mark.parametrize(
        ("content", "content_type"), [(JSON, "application/json"), (XML, "text/xml")]
    )
    @pytest.mark.simulated_network
    @async_test
    async def test_file_contents(self, content, content_type):
        with loopback_url(content, content_type=content_type, path="data") as url:
            result = await _titles({"url": url, "path": "items"})

        assert result == ["A", "B"]

    @async_test
    async def test_without_a_path_yields_the_whole_document(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_bytes(JSON)
        stream = async_fetchdata_pipe(conf={"url": path.as_uri()})
        items = [item async for item in stream]
        assert items == list(fetchdata_pipe(conf={"url": path.as_uri()}))
        assert items

    def test_minified_xml_parses(self, tmp_path):
        path = tmp_path / "data.xml"
        path.write_bytes(XML)
        items = fetchdata_pipe(conf={"url": path.as_uri(), "path": "items"})
        assert get_values(items, "title") == ["A", "B"]

    @pytest.mark.xfail(
        strict=True,
        raises=TypeError,
        reason="splitext keeps the query string in the extension ('json?token=abc'), "
        "so the JSON parser is never selected",
    )
    @pytest.mark.simulated_network
    @async_test
    async def test_query_string_does_not_defeat_extension(self):
        """Detect URL formats from extensions even when queries are present."""
        path = "export.json?token=abc"

        with loopback_url(JSON, content_type="application/json", path=path) as url:
            result = await _titles({"url": url, "path": "items"})

        assert result == ["A", "B"]

    @pytest.mark.xfail(
        strict=True,
        raises=UnicodeDecodeError,
        reason="encoding precedence is not yet implemented: XML is decoded with the "
        "configured encoding instead of the encoding its declaration names",
    )
    def test_declared_encoding_is_honored(self, tmp_path):
        path = tmp_path / "latin1.xml"
        declaration = '<?xml version="1.0" encoding="ISO-8859-1"?>'
        text = f"{declaration}<r><items><t>café</t></items></r>"
        path.write_bytes(text.encode("latin-1"))
        items = fetchdata_pipe(conf={"url": path.as_uri(), "path": "items"})
        assert get_values(items, "t") == ["café"]

    @async_test
    async def test_configured_encoding_decodes_json(self, tmp_path):
        path = tmp_path / "latin1.json"
        path.write_bytes('[{"t": "café"}]'.encode("latin-1"))
        conf: Conf = {"url": path.as_uri(), "encoding": "latin-1"}
        items = await alist(async_fetchdata_pipe(conf=conf))
        assert get_values(items, "t") == ["café"]
        assert get_values(fetchdata_pipe(conf=conf), "t") == ["café"]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="encoding precedence is not yet implemented: a JSON byte order mark "
        "does not yet win over a non-UTF-8 default encoding",
    )
    def test_json_byte_order_mark_beats_a_non_utf8_default(self, tmp_path, monkeypatch):
        monkeypatch.setitem(fetchdata.DEFAULTS, "encoding", "latin-1")
        path = tmp_path / "utf16.json"
        path.write_bytes('[{"t": "café"}]'.encode("utf-16"))
        items = fetchdata_pipe(conf={"url": path.as_uri()})
        assert get_values(items, "t") == ["café"]


FEED_PREFERENCES = [
    pytest.param({}, ["http://x/rss", "http://x/atom"], id="default"),
    pytest.param({"link_type": "atom+xml"}, ["http://x/atom"], id="narrowed"),
    pytest.param(
        {"link_type": ["atom+xml", "rss+xml"], "sort": True},
        ["http://x/atom", "http://x/rss"],
        id="reordered-sort",
    ),
]


class TestFeedautodiscovery:
    @pytest.mark.parametrize(("options", "expected"), FEED_PREFERENCES)
    @async_test
    async def test_conf_link_type_selects_and_orders_feeds(
        self, tmp_path, options, expected
    ):
        path = tmp_path / "page.html"
        path.write_text(_FEEDS_PAGE)
        conf = FeedAutoDiscoveryConf(url=path.as_uri(), **options)
        pipeline = Pipeline.from_module("feedautodiscovery", conf=conf)
        links = get_values(pipeline, "link")
        assert links == get_values(await alist(pipeline), "link") == expected


BOM_LINES = [
    pytest.param({}, "hello", id="stripped"),
    pytest.param({"strip_bom": False}, "\ufeffhello", id="kept"),
]


class TestFetchtext:
    @pytest.mark.parametrize(("options", "expected"), BOM_LINES)
    def test_bom_on_the_first_line(self, tmp_path, options, expected):
        path = tmp_path / "bom.txt"
        path.write_bytes("\ufeffhello\nworld\n".encode())
        conf = {"url": str(path)} | options
        assert list(fetchtext_pipe(conf=conf)) == [expected, "world"]

    @pytest.mark.parametrize(("options", "expected"), BOM_LINES)
    @async_test
    async def test_async_bom_on_the_first_line(self, tmp_path, options, expected):
        path = tmp_path / "bom.txt"
        path.write_bytes("\ufeffhello\nworld\n".encode())
        conf = {"url": str(path)} | options
        assert [line async for line in async_fetchtext_pipe(conf=conf)] == [
            expected,
            "world",
        ]


@pytest.fixture
def sqlite_path(tmp_path: Path) -> Path:
    path = tmp_path / "cars.sqlite"
    connection = sqlite3.connect(path)

    try:
        connection.execute("CREATE TABLE t(make TEXT, mileage INT)")
        connection.execute("INSERT INTO t VALUES ('ford', 7213)")
        connection.commit()
    finally:
        connection.close()

    return path


class TestFetchtable:
    @pytest.mark.xfail(
        strict=True,
        raises=(TypeError, UnicodeDecodeError),
        reason="binary tabular connectors are not yet implemented: fetchtable forwards "
        "the csv-only delimiter option to the sqlite reader (TypeError) and opens "
        "the binary source as text (UnicodeDecodeError); xlsx follows the same path",
    )
    @pytest.mark.filterwarnings("ignore::ResourceWarning")
    def test_fetchtable_reads_sqlite_fixture(self, sqlite_path: Path):
        """Ensure binary tabular sources open in binary mode and yield rows."""
        pipeline = Pipeline.from_module("fetchtable", conf={"url": str(sqlite_path)})
        item, failure = None, None

        try:
            item = pipeline.first()
        except (TypeError, UnicodeDecodeError) as error:
            failure = type(error)(*error.args)

        # The failed read leaks its file handle; drop the traceback that pins it and
        # collect here so the warning fires under this test's filter, not after it ends.
        if failure is not None:
            gc.collect()
            raise failure

        assert isinstance(item, Mapping)
        assert item.get("make") == "ford"


class TestXpathfetchpage:
    def test_xpathfetchpage_strips_xhtml_namespace_from_nested_keys(self):
        conf = XpathFetchPageConf(
            {"url": get_path("users.jyu.fi.html"), "xpath": "/html/body/p/a"}
        )

        assert next(xpathfetchpage(conf=conf)) == {
            "href": "http://www.w3.org/",
            "img": {"src": "http://www.w3.org/Icons/w3c_home", "alt": "W3C"},
        }
