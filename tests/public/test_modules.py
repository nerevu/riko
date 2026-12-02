# vim: sw=4:ts=4:expandtab
"""Provides public tests for built-in modules, module discovery, and import surfaces."""

from __future__ import annotations

import gc
import re
import sqlite3
from collections.abc import AsyncIterator, Generator, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from inspect import isawaitable
from itertools import count
from time import struct_time
from typing import TYPE_CHECKING, Any, cast

import pytest

from riko.bado._backend import HTTPStatusError, create_task_group, fail_after
from riko.bado._util import maybe_aclosing
from riko.bado.itertools import alist
from riko.base._config import DEF_CONCURRENCY_LIMIT
from riko.base._exceptions import InvalidPipelineError, RemovedOptionError
from riko.base._paths import get_path
from riko.coercion._dates import datetime_to_datedict
from riko.coercion._dynamic_conf import DynamicConf
from riko.definitions._context import Context
from riko.definitions._module_definition import ModuleDefinition
from riko.ext.codegen import (
    NameEntry,
    enum_member_name,
    gen_catalog_entries,
    generate_module_names,
)
from riko.modules._decorators import operator, processor, splitter
from riko.modules._metadata import (
    get_module_metadata,
    list_module_metadata,
    list_modules,
)
from riko.modules.aggregate import async_pipe as async_aggregate_pipe
from riko.modules.aggregate import pipe as aggregate_pipe
from riko.modules.count import pipe as count_pipe
from riko.modules.datebuilder import pipe as datebuilder_pipe
from riko.modules.fetchdata import async_pipe as async_fetchdata_pipe
from riko.modules.fetchdata import pipe as fetchdata_pipe
from riko.modules.fetchtext import async_pipe as async_fetchtext_pipe
from riko.modules.fetchtext import pipe as fetchtext_pipe
from riko.modules.filter import pipe as filter_pipe
from riko.modules.hash import pipe as hash_pipe
from riko.modules.input import pipe as input_pipe
from riko.modules.itembuilder import pipe as itembuilder_pipe
from riko.modules.join import pipe as join_pipe
from riko.modules.receive import async_pipe as async_receive_pipe
from riko.modules.receive import pipe as receive_pipe
from riko.modules.regex import async_pipe as async_regex
from riko.modules.regex import pipe as regex
from riko.modules.rename import pipe as rename
from riko.modules.send import async_pipe as async_send_pipe
from riko.modules.send import pipe as send_pipe
from riko.modules.slugify import pipe as slugify_pipe
from riko.modules.sort import pipe as sort_pipe
from riko.modules.strtransform import async_pipe as async_strtransform_pipe
from riko.modules.strtransform import pipe as strtransform_pipe
from riko.modules.subelement import pipe as subelement_pipe
from riko.modules.sum import pipe as sum_pipe
from riko.modules.timeout import async_pipe as timeout_async_pipe
from riko.modules.tokenizer import pipe as tokenizer
from riko.modules.udf import pipe as udf_pipe
from riko.modules.xpathfetchpage import pipe as xpathfetchpage
from riko.runtime._module_registry import register_module
from riko.runtime._pipeline import Pipeline
from riko.runtime._registrations import temporary_registrations
from riko.types._enums import CastType, SortableCastType
from riko.types.modules import (
    ConfArg,
    CountConf,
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
    FilterConf,
    FilterConfRule,
    InputConf,
    ItemBuilderConf,
    JoinConf,
    ReceiveConf,
    RegexConf,
    RegexConfRule,
    RenameConf,
    RenameConfRule,
    SortConf,
    SortConfRule,
    StrTransformConf,
    StrTransformConfRule,
    SubelementConf,
    SumConf,
    TokenizerConf,
    XpathFetchPageConf,
)
from tests import async_test, get_values
from tests._execution import build_pipe_wrapper, build_sync_definition
from tests._lifecycle import LOOKAHEAD, PARENTS, TOKENIZER_CONF
from tests._loopback import loopback_url
from tests._streams import PullLog

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Callable, Iterable
    from pathlib import Path

    from riko.types._streams import AsyncStream, Item
    from riko.types._wrappers import AsyncModuleWrapper
    from riko.types.modules import Conf

_ACME = "acme.mod"

_ACME_META = {
    "type": "operator",
    "subtype": "composer",
    "subtypes": {"composer"},
    "pollable": False,
    "loopable": False,
    "is_async": False,
}

_OMITTED = object()
_NUMBERS = ["1", "2", "3"]
_DATES = ["2019-01-01", "2020-05-01", "2024-11-12"]

_EARLIER_OFFSET_DATEDICT = datetime_to_datedict(
    datetime(2014, 12, 3, 9, tzinfo=timezone(timedelta(hours=8)))
)

_LATER_UTC_DATEDICT = datetime_to_datedict(datetime(2014, 12, 3, 2, tzinfo=UTC))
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

_NESTED = {"a": {"b": 1, "c": 2}}
_TYPED_SHAPED = {"type": "text/html", "value": "<b>"}
_FALLBACK = {"content": "fallback"}
_ZY = {"match": "z", "replace": "y"}

_COUNT_THEN_UPPER = StrTransformConf(
    rule=[
        StrTransformConfRule(transform="count", args="l"),
        StrTransformConfRule(transform="upper"),
    ]
)

_NON_STRING_WARNING = "Cannot apply upper to the non-string 2"
_EMPTY_KEYED = [{"": "a", "i": 0}]
_EMPTY_OTHERS = [{"": "a", "c": 1}, {"": "b", "c": 2}]

_MISSING_GROUPS = [
    {"x": "", "v": 1},
    {"v": 2},
    {"x": None, "v": 3},
    {"x": "None", "v": 4},
]

_NO_X = ["count skipped 2 items without a value for 'x'"]
_EMPTY_GROUPS = [{"": "a", "v": 1}, {"": "b", "v": 2}]
_BAD_IN_TWO_GROUPS = [{"x": "a", "v": "abc"}, {"x": "b", "v": None}, {"x": "a", "v": 1}]
_V_GROUPED_BY_X = SumConf(sum_key="v", group_key="x")
_V = SumConf(sum_key="v")
_VALID_TOTAL = [{"sum": Decimal("3.5")}]
_ONE_BAD = ["sum skipped 1 missing or non-numeric 'v' value"]
_REQUIRED = "requires the '{}' keyword"
_NOT_CALLABLE = "func must be callable, not int"

FETCH_MODULES = [
    "fetch",
    "fetchdata",
    "fetchpage",
    "fetchsitefeed",
    "fetchtable",
    "fetchtext",
]

MISSING_URL = "file:///nonexistent.xml"
JSON = b'{"items": [{"title": "A"}, {"title": "B"}]}'
XML = b"<root><items><title>A</title></items><items><title>B</title></items></root>"
USER_AGENT = "custom/1.0"
AB_ROWS = ({"content": "a"}, {"content": "b"})
STRING_FIELDS = [{"i": 0, "x": "web"}, {"i": 1}, {"i": 2, "x": None}]


class TestInput:
    def test_input_test_flag_scoped_to_test_context(self, monkeypatch):
        """
        Limit the auto-wired test flag to test contexts.

        Non-test contexts must still prompt for input.
        """
        monkeypatch.setattr("builtins.input", lambda *args: "typed")
        conf = InputConf({"prompt": "?", "default": "def", "type": CastType.TEXT})

        assert next(input_pipe(conf=conf, context=Context(test=True))) == "def"
        assert next(input_pipe(conf=conf, context=Context(test=False))) == "typed"
        assert next(input_pipe(conf=conf)) == "typed"

    def test_input_empty_inputs_uses_default(self, monkeypatch):
        monkeypatch.setattr(
            "builtins.input", lambda *args: pytest.fail("input() should not be called")
        )
        conf = InputConf({"prompt": "?", "default": "def", "type": CastType.TEXT})

        assert next(input_pipe(conf=conf, inputs={})) == "def"
        assert next(input_pipe(conf=conf, context=Context(inputs={}))) == "def"
        assert Context().inputs is None

    def test_input_conf_test_flag_uses_default(self, monkeypatch):
        monkeypatch.setattr(
            "builtins.input", lambda *args: pytest.fail("input() should not be called")
        )
        conf = InputConf(
            {"prompt": "How old are you?", "type": CastType.INT, "test": True}
        )
        assert next(input_pipe(conf=conf)) == 0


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
        body = b"<title>Not Found</title>"

        with loopback_url(body, status=404, path="missing.html") as url:
            conf = FetchPageConf({"url": url, "start": "<title>", "end": "</title>"})
            pipeline = Pipeline.from_module("fetchpage", conf=conf)

            with pytest.raises(HTTPStatusError):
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


# Numeric operands compare numerically; anything else, including a mixed pair and
# a non-finite value, compares as text.
ORDERED_COMPARES = [
    pytest.param(["9", "10"], "greater", "9", ["10"], id="numeric-strings"),
    pytest.param([9, 10], "greater", 9, [10], id="numbers"),
    pytest.param(["apple", "banana"], "greater", "apple", ["banana"], id="words"),
    pytest.param(["10", "apple"], "greater", "banana", [], id="mixed-is-text"),
    pytest.param(["nan", "5"], "greater", "9", ["nan"], id="nan-is-text"),
    pytest.param(["-inf"], "less", "-5", [], id="inf-is-text"),
]

STRING_FIELDS += [{"i": 3, "x": ""}, {"i": 4, "x": "none of these"}]
STRING_FIELDS += [{"i": 5, "x": "Straße"}]
STRING_COMPARES = [
    pytest.param("contains", "non", [4], id="contains-skips-missing"),
    pytest.param("matches", "^N", [], id="matches-skips-missing"),
    pytest.param("doesnotcontain", "web", [3, 4, 5], id="doesnotcontain-skips-missing"),
    pytest.param("contains", "", [0, 3, 4, 5], id="empty-string-is-a-value"),
    pytest.param("contains", "STRASSE", [5], id="caseless-contains"),
    pytest.param("doesnotcontain", "STRASSE", [0, 3, 4], id="caseless-doesnotcontain"),
]


class TestFilter:
    @pytest.mark.parametrize(("values", "op", "value", "expected"), ORDERED_COMPARES)
    def test_filter_ordered_compare(self, values, op, value, expected):
        items = [{"x": x} for x in values]
        rule = FilterConfRule(field="x", op=op, value=value)
        conf = FilterConf({"rule": rule})
        assert get_values(filter_pipe(items, conf=conf), "x") == expected

    @pytest.mark.parametrize(("op", "value", "expected"), STRING_COMPARES)
    def test_filter_string_compare(self, op, value, expected):
        rule = FilterConfRule(field="x", op=op, value=value)
        conf = FilterConf({"rule": rule})
        assert get_values(filter_pipe(STRING_FIELDS, conf=conf), "i") == expected

    def test_filter_warns_and_ignores_an_out_of_range_date(self, riko_warnings):
        items = [{"x": 10**19}, {"y": 1}, {"x": None}, {"x": "2020-01-01"}]
        rule = FilterConfRule(field="x", op="after", value="2019-01-01")
        conf = FilterConf({"rule": rule})

        assert get_values(filter_pipe(items, conf=conf), "x") == ["2020-01-01"]

        assert ["out of range" in r.getMessage() for r in riko_warnings.records] == [
            True
        ]


class TestDatebuilder:
    @pytest.mark.parametrize(
        "content", [10**19, "99999999999999999999"], ids=["epoch", "digits"]
    )
    def test_datebuilder_rejects_an_out_of_range_date(self, content):
        with pytest.raises(ValueError, match="got an unrecognized date"):
            next(datebuilder_pipe({"content": content}))


class TestItembuilder:
    def test_keys_keep_their_spelling(self):
        conf = ItemBuilderConf(attrs=[{"key": "Title", "value": "x"}])
        assert [dict(item) for item in itembuilder_pipe(conf=conf)] == [{"Title": "x"}]


# Each row: the input item, the rule's ``field`` and ``newval``, and the output.
RENAME_LOOKUPS = [
    pytest.param(_NESTED, "a.b", "x", {"a": {"c": 2}, "x": 1}, id="dotted-rename"),
    pytest.param({"a": 1}, "A", "x", {"x": 1}, id="case-variant-rename"),
    pytest.param(_NESTED, "a.b", None, {"a": {"c": 2}}, id="dotted-delete"),
    pytest.param(
        {"Title": "x"}, "Title", "new.name", {"new": {"name": "x"}}, id="dotted-newval"
    ),
    pytest.param(
        {"content": "a", "summary": _TYPED_SHAPED},
        "content",
        "x",
        {"summary": _TYPED_SHAPED, "x": "a"},
        id="typed-shaped-field-untouched",
    ),
]


class TestRename:
    @pytest.mark.parametrize(("item", "field", "newval", "expected"), RENAME_LOOKUPS)
    def test_rename_moves_the_field_it_reads(self, item, field, newval, expected):
        """A dotted or case-variant ``field`` is removed from where it was read."""
        conf = RenameConf({"rule": RenameConfRule(field=field, newval=newval)})
        assert dict(next(rename(item, conf=conf))) == expected

    def test_rename_skips_absent_field(self):
        """A rename rule naming an absent field leaves the item untouched."""
        conf = RenameConf({"rule": RenameConfRule(field="content", newval="greeting")})
        assert next(rename({"title": "hi"}, conf=conf)) == {"title": "hi"}

    def test_rename_renames_present_falsy_field(self):
        """A present-but-falsy value is still renamed (absent ≠ present-``None``)."""
        conf = RenameConf({"rule": RenameConfRule(field="content", newval="greeting")})
        assert next(rename({"content": ""}, conf=conf)) == {"greeting": ""}

    def test_rename_to_the_empty_key(self):
        """An empty ``newval`` renames to the empty key; an omitted one deletes."""
        conf = RenameConf({"rule": RenameConfRule(field="content", newval="")})
        assert dict(next(rename({"content": "hi"}, conf=conf))) == {"": "hi"}


_rule = partial(RegexConfRule, field="content")
_parallel = partial(_rule, seriesmatch=False)

# Each row: the rules, the conf's per-field ``default``, the input, and the output.
REGEX_CASES = [
    pytest.param(
        [_rule(match="(hello)", replace="[$1]")],
        {},
        "say hello world",
        "say [hello] world",
        id="group-keeps-context",
    ),
    pytest.param(
        [_rule(match="l", replace="LL")],
        {},
        "say hello world",
        "say heLLLLo worLLd",
        id="longer-replacement-shifts",
    ),
    pytest.param(
        [_rule(match="(a?)", replace="[$1]")],
        {},
        "say",
        "[]s[a][]y[]",
        id="zero-width-group",
    ),
    pytest.param(
        [_rule(match="(hello)", replace=r"[\g<1>]", nativereplace=True)],
        {},
        "say hello world",
        "say [hello] world",
        id="native-replace-group",
    ),
    pytest.param(
        [_rule(match="(hello)", replace=r"\1 costs $5", nativereplace=True)],
        {},
        "say hello world",
        "say hello costs $5 world",
        id="native-replace-keeps-dollar",
    ),
    pytest.param(
        [_rule(match="$", replace="!")], {}, "say hi", "say hi!", id="end-anchor"
    ),
    pytest.param(
        [_rule(match="^", replace="!")], {}, "say hi", "!say hi", id="start-anchor"
    ),
    pytest.param(
        [_rule(match="(h)(e)", replace="$2$1"), _rule(match="(o)", replace="<$1>")],
        {},
        "say hello world",
        "say ehll<o> w<o>rld",
        id="two-rules",
    ),
    pytest.param(
        [
            _rule(match="a", replace="b"),
            _rule(match="b", replace="c", casematch=True),
            _rule(match="c", replace="d"),
        ],
        {},
        "a",
        "d",
        id="alternating-flags-keep-order",
    ),
    pytest.param(
        [_rule(match="hello.*", replace="bye")],
        {},
        "Hello hello",
        "bye",
        id="case-insensitive-by-default",
    ),
    pytest.param(
        [_rule(match="hello.*", replace="bye", casematch=True)],
        {},
        "Hello hello",
        "Hello bye",
        id="casematch",
    ),
    pytest.param(
        [
            _parallel(match="a", replace="A", singlelinematch=True),
            _parallel(match="b", replace="B", singlelinematch=True),
        ],
        {},
        "aba",
        "ABa",
        id="first-match-limit-per-parallel-rule",
    ),
    pytest.param(
        [
            _rule(match="(?P<code>a)", replace="x"),
            _rule(match="(?P<code>b)", replace="y"),
        ],
        {},
        "ab",
        "xy",
        id="shared-group-name",
    ),
    pytest.param(
        [_rule(match="(b)", replace="c"), _rule(match=r"(a)\1", replace="x")],
        {},
        "aa b",
        "x c",
        id="backreference",
    ),
    pytest.param(
        [_parallel(match="a", replace="b"), _parallel(match="b", replace="a")],
        {},
        "ab",
        "ba",
        id="parallel-rules-swap",
    ),
    pytest.param(
        [_rule(match="a", replace="b"), _rule(match="b", replace="a")],
        {},
        "ab",
        "aa",
        id="serial-chain",
    ),
    pytest.param(
        [_rule(match="z", replace="y")], _FALLBACK, "abc", "fallback", id="default"
    ),
    pytest.param(
        [_rule(match="a", replace="b")], _FALLBACK, "a", "b", id="default-unused"
    ),
    pytest.param(
        [_rule(match="a", replace="b"), _rule(match="z", replace="y")],
        _FALLBACK,
        "a",
        "b",
        id="default-unused-when-an-earlier-rule-matched",
    ),
    pytest.param(
        [_parallel(match="z", replace="y"), _parallel(match="a", replace="b")],
        _FALLBACK,
        "a",
        "b",
        id="default-unused-when-a-parallel-rule-matched",
    ),
    pytest.param(
        [_rule(match="^$", replace="X")], {}, "", "X", id="whole-anchor-on-empty"
    ),
    pytest.param(
        [_rule(match="^", replace="!")], {}, "", "!", id="start-anchor-on-empty"
    ),
    pytest.param(
        [_rule(match="^$", replace="X")],
        _FALLBACK,
        "",
        "X",
        id="default-unused-when-empty-text-matches",
    ),
    pytest.param(
        [_rule(match="z", replace="y")],
        {"title": "fallback"},
        "abc",
        "abc",
        id="default-for-another-field",
    ),
    pytest.param(
        [
            _rule(match="a", replace="b"),
            RegexConfRule(field="Content", match="b", replace="c"),
            _rule(match="c", replace="d"),
        ],
        {},
        "a",
        "d",
        id="case-variant-field-spellings",
    ),
]

# Each row: the rules, the item, and the rewritten item (spelled as the item stores it).
REGEX_FIELD_LOOKUPS = [
    pytest.param(
        [_rule(field="Straße", match="a", replace="b")],
        {"STRASSE": "a"},
        {"STRASSE": "b"},
        id="casefolded-field",
    ),
    pytest.param(
        [
            _parallel(field="Straße", match="a", replace="b"),
            _parallel(field="STRASSE", match="b", replace="c"),
        ],
        {"STRASSE": "ab"},
        {"STRASSE": "bc"},
        id="casefolded-fields-share-a-pass",
    ),
    pytest.param(
        [_rule(match="a", replace="b")],
        {"content": "a", "summary": _TYPED_SHAPED},
        {"content": "b", "summary": _TYPED_SHAPED},
        id="typed-shaped-field-untouched",
    ),
]

# Each row: a mapping rule and the error it raises. A ``default`` belongs on the conf,
# keyed by field, not on a rule.
REGEX_RULE_REJECTIONS = [
    pytest.param(
        {"field": "content", **_ZY, "default": "x"},
        r"conf\['default'\]",
        id="rule-default",
    ),
    pytest.param(
        {"field": None, **_ZY}, "requires the 'field' conf key", id="null-field"
    ),
]


class TestRegex:
    @pytest.mark.parametrize(("rules", "default", "text", "expected"), REGEX_CASES)
    def test_rules_rewrite_the_field(self, rules, default, text, expected):
        conf = RegexConf({"rule": rules, "default": default})
        assert next(regex({"content": text}, conf=conf)) == {"content": expected}

    @pytest.mark.parametrize(("rules", "default", "text", "expected"), REGEX_CASES)
    @async_test
    async def test_async_rules_rewrite_the_field(self, rules, default, text, expected):
        conf = RegexConf({"rule": rules, "default": default})
        async with maybe_aclosing(async_regex({"content": text}, conf=conf)) as stream:
            assert await anext(stream) == {"content": expected}

    def test_a_mapping_rule_keeps_native_replace(self):
        """A plain-mapping rule carries ``nativereplace`` through to the rewrite."""
        rule = {
            "field": "content",
            "match": "(hello)",
            "replace": r"\g<1>$1",
            "nativereplace": True,
        }
        item = next(regex({"content": "say hello"}, conf=DynamicConf({"rule": rule})))
        assert item == {"content": "say hello$1"}

    @pytest.mark.parametrize(("rules", "item", "expected"), REGEX_FIELD_LOOKUPS)
    def test_rules_find_their_field_caselessly(self, rules, item, expected):
        """Fields match by case folding; the rewrite keeps the item's spelling."""
        result = next(regex(item, conf=RegexConf({"rule": rules})))
        assert dict(result) == expected

    def test_a_dotted_field_rewrites_the_nested_value(self):
        conf = RegexConf({"rule": _rule(field="a.b", match="x", replace="z")})
        item = next(regex({"a": {"b": "x y"}}, conf=conf))
        assert dict(item) == {"a": {"b": "z y"}}

    @async_test
    async def test_async_dotted_field_rewrites_the_nested_value(self):
        conf = RegexConf({"rule": _rule(field="a.b", match="x", replace="z")})
        stream = async_regex({"a": {"b": "x y"}}, conf=conf)

        async with maybe_aclosing(stream) as items:
            assert dict(await anext(items)) == {"a": {"b": "z y"}}

    def test_regex_skips_absent_field(self):
        """A regex rule naming an absent field leaves the item untouched."""
        conf = RegexConf(
            {"rule": RegexConfRule(field="content", match="l", replace="L")}
        )
        assert next(regex({"title": "hi"}, conf=conf)) == {"title": "hi"}

    def test_regex_rejects_a_missing_group_reference(self):
        conf = RegexConf({"rule": _rule(match="(hello)", replace="$3")})

        with pytest.raises(re.error, match="invalid group reference 3"):
            next(regex({"content": "say hello world"}, conf=conf))

    @pytest.mark.parametrize(("rule", "match"), REGEX_RULE_REJECTIONS)
    def test_regex_rejects_an_invalid_mapping_rule(self, rule, match):
        with pytest.raises(TypeError, match=match):
            next(regex({"content": "abc"}, conf=DynamicConf({"rule": rule})))


# Each row: the item, the conf's ``token_key``, and the tokens the path yields.
SUBELEMENT_CASES = [
    pytest.param({"a": {"b": None}}, "content", [{"content": None}], id="null-keyed"),
    pytest.param({"a": {"b": None}}, None, [None], id="null-raw"),
    pytest.param({"a": {"b": 0}}, "content", [{"content": 0}], id="falsy-kept"),
    pytest.param({"a": {"c": 1}}, "content", [], id="missing-leaf"),
    pytest.param({"a": None}, "content", [], id="missing-parent"),
    pytest.param({"a": {"b": ["x", "y"]}}, "", [{"": "x"}, {"": "y"}], id="empty-key"),
]


class TestSubelement:
    @pytest.mark.parametrize(("item", "token_key", "expected"), SUBELEMENT_CASES)
    def test_path_yields_its_tokens(self, item, token_key, expected):
        conf = SubelementConf(path="a.b", token_key=token_key)
        assert list(subelement_pipe(item, conf=conf)) == expected


# Each row: the conf's ``token_key`` and the tokens ``"a,b"`` splits into.
TOKENIZER_KEYS = [
    pytest.param("", [{"": "a"}, {"": "b"}], id="empty-key"),
    pytest.param(None, [{"content": "a"}, {"content": "b"}], id="null-key-defaults"),
]


class TestTokenizer:
    @pytest.mark.parametrize(("token_key", "expected"), TOKENIZER_KEYS)
    def test_tokens_take_the_token_key(self, token_key, expected):
        conf = TokenizerConf(delimiter=",", token_key=token_key)
        assert list(tokenizer({"content": "a,b"}, conf=conf)) == expected


class TestHash:
    def test_hash_is_the_same_under_every_hash_seed(self, hash_seed_probes):
        """Two interpreters with different hash seeds produce the same hash."""
        assert {probes["hash"] for probes in hash_seed_probes.values()} == {913045020}


SLUGIFY_CASES = [
    pytest.param("北京 市", "bei-jing-shi", id="han-transliteration"),
    pytest.param("ß straße", "ss-strasse", id="eszett-expansion"),
]


class TestSlugify:
    @pytest.mark.parametrize(("content", "slug"), SLUGIFY_CASES)
    def test_non_ascii_content_transliterates(self, content, slug):
        assert get_values(slugify_pipe({"content": content}), "slugify") == [slug]


class TestStrtransform:
    def test_a_str_rule_after_count_keeps_the_count(self, caplog):
        stream = strtransform_pipe({"content": "hello"}, conf=_COUNT_THEN_UPPER)
        assert get_values(stream, "strtransform") == [2]
        assert [r.message for r in caplog.records] == [_NON_STRING_WARNING]

    @async_test
    async def test_async_a_str_rule_after_count_keeps_the_count(self, caplog):
        stream = async_strtransform_pipe({"content": "hello"}, conf=_COUNT_THEN_UPPER)
        items = [item async for item in stream]
        assert get_values(items, "strtransform") == [2]
        assert [r.message for r in caplog.records] == [_NON_STRING_WARNING]


def _gen_foo_rows() -> Iterator[Item]:
    for i in count():
        yield {"x": "foo", "i": i}


# Each row: the input, the conf, the stream joined against, and the output.
JOIN_KEYS = [
    pytest.param(
        _EMPTY_KEYED,
        JoinConf(join_key=""),
        _EMPTY_OTHERS,
        [{"": "a", "i": 0, "c": 1}],
        id="empty-join-key",
    ),
    pytest.param(
        _EMPTY_KEYED,
        JoinConf(other_join_key=""),
        _EMPTY_OTHERS,
        [{"": "a", "i": 0, "c": 1}],
        id="empty-other-join-key",
    ),
    pytest.param(
        [{"": "a"}],
        JoinConf(join_key=""),
        [{"": "b"}],
        [],
        id="empty-join-key-mismatch",
    ),
    pytest.param(
        [{"x": "a"}],
        JoinConf(join_key="x", other_join_key=""),
        [{"": "a", "c": 1}, {"x": "a", "c": 2}],
        [{"x": "a", "": "a", "c": 1}],
        id="empty-other-join-key-beside-join-key",
    ),
    pytest.param(
        [{"x": "Straße", "i": 0}],
        JoinConf(join_key="x", lower=True),
        [{"x": "STRASSE", "c": 1}, {"x": "STRAND", "c": 2}],
        [{"x": "STRASSE", "i": 0, "c": 1}],
        id="lower-is-caseless",
    ),
    pytest.param(
        [{"x": 1}, {"x": 2}],
        JoinConf(),
        [{"x": 1, "y": "a"}, {"x": 3, "y": "b"}],
        [{"x": 1, "y": "a"}, {"x": 3, "y": "b"}] * 2,
        id="keyless-cross-join-other-wins",
    ),
]


class TestJoin:
    @pytest.mark.parametrize(("items", "conf", "other", "expected"), JOIN_KEYS)
    def test_join_on_keys(self, items, conf, other, expected):
        assert list(join_pipe(items, conf=conf, other=other)) == expected

    def test_keyed_join_does_not_materialize_its_primary(self):
        """``other`` is the replayed side, so an unbounded primary must still emit."""
        source = PullLog(_gen_foo_rows())
        other = [{"x": "bar", "c": 4}, {"x": "foo", "c": 5}]
        conf = JoinConf(join_key="x")
        joined = join_pipe(source, conf=conf, other=other)

        assert next(joined) == {"x": "foo", "i": 0, "c": 5}
        assert len(source.pulled) <= LOOKAHEAD
        assert next(joined) == {"x": "foo", "i": 1, "c": 5}
        assert len(source.pulled) <= 1 + LOOKAHEAD

    def test_cross_join_does_not_materialize_its_primary(self):
        """The keyless cross join is lazy in its primary stream too."""
        source = PullLog(_gen_foo_rows())
        joined = join_pipe(source, other=[{"c": 5}])

        assert next(joined) == {"x": "foo", "i": 0, "c": 5}
        assert len(source.pulled) <= LOOKAHEAD


SORTABLE_VALUES = [
    pytest.param(SortableCastType.FLOAT, _NUMBERS, id="float"),
    pytest.param(SortableCastType.DECIMAL, _NUMBERS, id="decimal"),
    pytest.param(SortableCastType.DATE, _DATES, id="date"),
    pytest.param(SortableCastType.DATETIME, _DATES, id="datetime"),
]

# Each row: the untyped (or typed) rule's values, its ``type``, and the ascending order.
UNTYPED_SORTS = [
    pytest.param(["10", "9", "100"], None, ["9", "10", "100"], id="numeric-strings"),
    pytest.param(["10", "apple", "9"], None, ["10", "9", "apple"], id="mixed-is-text"),
    pytest.param(["inf", "5"], None, ["5", "inf"], id="non-finite-is-text"),
    pytest.param(["10", "9"], SortableCastType.TEXT, ["10", "9"], id="explicit-text"),
    pytest.param(
        [_LATER_UTC_DATEDICT, _EARLIER_OFFSET_DATEDICT],
        None,
        [_EARLIER_OFFSET_DATEDICT, _LATER_UTC_DATEDICT],
        id="date-dicts-by-moment",
    ),
]


class TestSort:
    @pytest.mark.parametrize("dir_", ["asc", "desc"])
    @pytest.mark.parametrize(("vals", "typ", "ascending"), UNTYPED_SORTS)
    def test_untyped_sort_is_numeric_only_when_every_value_is(
        self, dir_, vals, typ, ascending
    ):
        """An untyped rule sorts numbers numerically only if all values are numbers."""
        rule = SortConfRule(field="n", dir=dir_, type=typ)
        items = [{"n": val} for val in vals]
        expected = ascending if dir_ == "asc" else list(reversed(ascending))
        assert get_values(sort_pipe(items, conf=SortConf(rule=rule)), "n") == expected

    @pytest.mark.parametrize("dir_", ["asc", "desc"])
    @pytest.mark.parametrize(("typ", "vals"), SORTABLE_VALUES)
    def test_sort_fillers_stay_orderable(self, dir_, typ, vals: list[str]):
        """
        An unparseable numeric field degrades to an orderable filler, not NaN.

        A missing field groups apart from it: first ascending, last descending,
        regardless of where either sat in the input.
        """
        rule = SortConfRule(field="n", dir=dir_, type=typ)
        conf = SortConf(rule=rule)

        if dir_ == "asc":
            expected = [None, "abc", *vals]
        else:
            expected = [*reversed(vals), "abc", None]

        mid = [
            {"n": vals[2]},
            {"x": "abc"},
            {"n": "abc"},
            {"n": vals[0]},
            {"n": vals[1]},
        ]
        first = [
            {"n": "abc"},
            {"x": "abc"},
            {"n": vals[2]},
            {"n": vals[0]},
            {"n": vals[1]},
        ]

        assert get_values(sort_pipe(mid, conf=conf), "n") == expected
        assert get_values(sort_pipe(first, conf=conf), "n") == expected

    def test_sort_missing_field_is_not_the_cast_default(self):
        """A missing numeric field groups first instead of sorting as ``0``."""
        items = [{"n": "3"}, {"x": "no number"}, {"n": "-5"}]
        conf = SortConf(rule=SortConfRule(field="n", type=SortableCastType.INT))

        assert get_values(sort_pipe(items, conf=conf), "n") == [None, "-5", "3"]

    def test_sort_rule_default_sorts_missing_field_as_that_value(self):
        """A rule ``default`` stands in for the missing field, cast like a value."""
        items = [{"n": "3"}, {"x": "no number"}, {"n": "-5"}]
        rule = SortConfRule(field="n", type=SortableCastType.INT, default="0")
        conf = SortConf(rule=rule)

        assert get_values(sort_pipe(items, conf=conf), "n") == ["-5", None, "3"]

    @pytest.mark.parametrize("dir_", ["asc", "desc"])
    def test_untyped_sort_groups_items_lacking_the_field(self, dir_):
        """An untyped rule never compares a missing-field filler with real values."""
        early = struct_time((2012, 5, 11, 10, 1, 0, 4, 132, 1))
        late = struct_time((2014, 8, 27, 2, 2, 12, 2, 239, 0))
        items = [{"d": late}, {"x": "no date"}, {"d": None}, {"d": early}]
        conf = SortConf(rule=SortConfRule(field="d", dir=dir_))

        if dir_ == "asc":
            expected = [None, None, early, late]
        else:
            expected = [late, early, None, None]

        assert get_values(sort_pipe(items, conf=conf), "d") == expected


# Each row: the items, the ``count_key``, the counts, and the warnings logged.
COUNT_GROUPS = [
    pytest.param(
        [{"": "a"}, {"": "b"}, {"": "a"}], "", [{"a": 2}, {"b": 1}], [], id="empty-key"
    ),
    pytest.param(
        _MISSING_GROUPS,
        "x",
        [{"": 1}, {"None": 1}],
        _NO_X,
        id="missing-and-null-skipped",
    ),
]


class TestCount:
    @pytest.mark.parametrize(
        ("items", "count_key", "expected", "warnings"), COUNT_GROUPS
    )
    def test_count_groups_by_present_values(
        self, items, count_key, expected, warnings, caplog
    ):
        counts = count_pipe(items, conf=CountConf(count_key=count_key))
        assert list(counts) == expected
        assert [r.message for r in caplog.records] == warnings

    def test_count_key_values_containing_dots_stay_literal(self):
        items = [{"title": "riko pt. 1"}, {"title": "riko pt. 2"}]
        counts = count_pipe(items, conf={"count_key": "title"})
        assert list(counts) == [{"riko pt. 1": 1}, {"riko pt. 2": 1}]


# Each row: the items, the conf, the sums, and the warnings logged.
SUM_GROUPS = [
    pytest.param(
        _EMPTY_GROUPS,
        SumConf(sum_key="v", group_key=""),
        [{"a": Decimal(1)}, {"b": Decimal(2)}],
        [],
        id="empty-group-key",
    ),
    pytest.param(
        _MISSING_GROUPS,
        _V_GROUPED_BY_X,
        [{"": Decimal(1)}, {"None": Decimal(4)}],
        ["sum skipped 2 items without a value for 'x'"],
        id="missing-and-null-groups-skipped",
    ),
    pytest.param(
        _BAD_IN_TWO_GROUPS,
        _V_GROUPED_BY_X,
        [{"a": Decimal(1)}, {"b": Decimal(0)}],
        ["sum skipped 2 missing or non-numeric 'v' values"],
        id="bad-values-in-two-groups-warn-once",
    ),
    pytest.param(
        [{"v": 1}, {}, {"v": "2.5"}], _V, _VALID_TOTAL, _ONE_BAD, id="missing-value"
    ),
    pytest.param(
        [{"v": 1}, {"v": None}, {"v": "2.5"}],
        _V,
        _VALID_TOTAL,
        _ONE_BAD,
        id="null-value",
    ),
    pytest.param(
        [{"v": 1}, {"v": ""}, {"v": "2.5"}],
        _V,
        _VALID_TOTAL,
        _ONE_BAD,
        id="empty-value",
    ),
    pytest.param(
        [{"v": 1}, {"v": "abc"}, {"v": "2.5"}],
        _V,
        _VALID_TOTAL,
        _ONE_BAD,
        id="text-value",
    ),
]


class TestSum:
    @pytest.mark.parametrize(("items", "conf", "expected", "warnings"), SUM_GROUPS)
    def test_sum_skips_what_it_cannot_sum(
        self, items, conf, expected, warnings, caplog
    ):
        assert list(sum_pipe(items, conf=conf)) == expected
        assert [r.message for r in caplog.records] == warnings

    def test_sum_group_names_containing_dots_stay_literal(self):
        items = [{"x": "riko pt. 1", "v": 1}, {"x": "riko pt. 2", "v": 2}]
        sums = sum_pipe(items, conf=_V_GROUPED_BY_X)
        assert [dict(s) for s in sums] == [
            {"riko pt. 1": Decimal(1)},
            {"riko pt. 2": Decimal(2)},
        ]


class _FalsyFunc:
    """A receive ``func`` whose truth value is False."""

    def __len__(self) -> int:
        return 0

    def __call__(self, item: Item) -> dict[str, object]:
        return {**item, "seen": True}


class _FalsyCount:
    """An aggregate ``func`` whose truth value is False."""

    def __len__(self) -> int:
        return 0

    def __call__(self, stream: Iterable[Item]) -> list[dict[str, int]]:
        return [{"n": len(list(stream))}]


class TestReceive:
    def test_receive_applies_a_falsy_func(self):
        conf = ReceiveConf(name="falsy-func", wait=0.01, max_wait=2)
        receiver = receive_pipe(conf=conf, func=_FalsyFunc())
        next(receiver)
        list(send_pipe([{"x": 0}], others=["falsy-func"]))
        received = next(item for item in receiver if "state" not in item)
        assert received == {"x": 0, "seen": True}

    @async_test
    async def test_async_receive_applies_a_falsy_func(self):
        received: list[Item] = []

        async def collect() -> None:
            conf = ReceiveConf(name="async-falsy-func")
            stream = async_receive_pipe(conf=conf, func=_FalsyFunc())
            received.extend([item async for item in stream])

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(collect)
                await alist(async_send_pipe([{"x": 0}], others=["async-falsy-func"]))

        assert received == [{"x": 0, "seen": True}]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="releasing a receive channel when its pipe is closed early is not yet "
        "implemented",
    )
    def test_receive_closed_early_releases_its_channel(self):
        conf = ReceiveConf(name="closed-early", wait=0.01, max_wait=2)
        first = receive_pipe(conf=conf)
        assert isinstance(first, Generator)
        next(first)
        first.close()
        second = receive_pipe(conf=conf, func=_FalsyFunc())
        next(second)
        list(send_pipe([{"x": 0}], others=["closed-early"]))
        received = next((item for item in second if "state" not in item), None)
        assert received == {"x": 0, "seen": True}

    @pytest.mark.xfail(
        strict=True,
        raises=TimeoutError,
        reason="a bounded async receive wait is not yet implemented",
    )
    @async_test
    async def test_async_receive_without_a_publisher_stops_after_max_wait(self):
        conf = ReceiveConf(name="never-published", max_wait=0.05)

        with fail_after(1):
            assert await alist(async_receive_pipe(conf=conf)) == []


class TestSend:
    def test_send_populates_ids_when_given(self):
        """The explicit ``ids`` parameter records each target's delivery id."""
        receiver = receive_pipe(conf={"name": "id-target", "wait": 0.01, "max_wait": 2})
        next(receiver)
        ids: dict[str, int] = {}
        list(send_pipe([{"x": 0}], others=["id-target"], ids=ids))
        assert isinstance(ids.get("id-target"), int)


async def _agen_xs() -> AsyncStream:
    for x in range(2):
        yield {"x": x}


async def _async_count(items: AsyncIterable[Item]) -> list[Item]:
    return [{"n": len([item async for item in items])}]


ASYNC_AGGREGATE_FUNCS = [
    pytest.param(lambda stream: [{"n": len(list(stream))}], id="sync-func-drained"),
    pytest.param(_async_count, id="async-func-async-stream"),
]


class TestAsyncAggregate:
    @pytest.mark.parametrize("func", ASYNC_AGGREGATE_FUNCS)
    @async_test
    async def test_async_source(self, func: object):
        """A sync func gets the collected items; an async func gets the async stream."""
        result = async_aggregate_pipe(_agen_xs(), func=func)
        assert [item async for item in result] == [{"n": 2}]


class TestUdf:
    def test_sync_call_rejects_an_awaitable_result(self):
        async def double(item):
            return {"y": item["x"] * 2}

        def deferred(item):
            return double(item)

        with pytest.raises(InvalidPipelineError, match="udf func"):
            list(udf_pipe([{"x": 1}], func=deferred))


# Each row: the pipe, its operand, the value given (if any), and the error message.
MISSING_OPERANDS = [
    pytest.param(udf_pipe, "func", _OMITTED, _REQUIRED, id="udf-omitted"),
    pytest.param(aggregate_pipe, "func", _OMITTED, _REQUIRED, id="aggregate-omitted"),
    pytest.param(join_pipe, "other", _OMITTED, _REQUIRED, id="join-omitted"),
    pytest.param(send_pipe, "others", _OMITTED, _REQUIRED, id="send-omitted"),
    pytest.param(udf_pipe, "func", 0, _NOT_CALLABLE, id="udf-uncallable"),
    pytest.param(aggregate_pipe, "func", 0, _NOT_CALLABLE, id="aggregate-uncallable"),
    pytest.param(send_pipe, "others", [], _REQUIRED, id="send-empty"),
]

# Each row: the pipe, its falsy operand, and the output over ``[{"x": 0}]``.
FALSY_OPERANDS = [
    pytest.param(
        udf_pipe, {"func": _FalsyFunc()}, [{"x": 0, "seen": True}], id="udf-func"
    ),
    pytest.param(
        aggregate_pipe, {"func": _FalsyCount()}, [{"n": 1}], id="aggregate-func"
    ),
    pytest.param(join_pipe, {"other": []}, [], id="join-empty-other"),
]


class TestRequiredOperands:
    @pytest.mark.parametrize(("pipe", "kwargs", "expected"), FALSY_OPERANDS)
    def test_falsy_operand_is_used(
        self, pipe: Any, kwargs: dict[str, object], expected: list[Item]
    ):
        """A present but falsy operand is used, not rejected as missing."""
        assert list(pipe([{"x": 0}], **kwargs)) == expected

    @pytest.mark.parametrize(("pipe", "operand", "value", "match"), MISSING_OPERANDS)
    def test_missing_operand_raises(
        self, pipe: Any, operand: str, value: object, match: str
    ):
        """An omitted, empty, or uncallable operand is a call-site error."""
        kwargs = {} if value is _OMITTED else {operand: value}

        with pytest.raises(TypeError, match=match.format(operand)):
            list(pipe([{"x": 0}], **kwargs))


NON_LOOPABLE_FILTERS = [
    pytest.param(None, "source", id="sources"),
    pytest.param("processor", None, id="processors"),
]


def _acme_definition(**attrs: object) -> ModuleDefinition:
    """Defines an ``acme.mod`` pass-through module whose pipe carries ``attrs``."""
    return build_sync_definition(build_pipe_wrapper(**attrs), name=_ACME)


class TestListModules:
    def test_filter_non_loopable_modules(self):
        modules = list_module_metadata(loopable=False)
        assert modules
        assert all(not module.loopable for module in modules)

        names = {module.name for module in modules}
        assert "input" in names
        assert "count" in names
        assert "split" in names
        assert "dateformat" not in names

    @pytest.mark.parametrize(("kind", "subtype"), NON_LOOPABLE_FILTERS)
    def test_filter_non_loopable_by_kind(self, kind: str | None, subtype: str | None):
        modules = list_modules(type=kind, subtype=subtype, loopable=False)
        assert modules == ["input"]

    def test_registered_module_appears_in_catalog(self):
        with temporary_registrations():
            register_module(_acme_definition(name=_ACME, **_ACME_META))
            assert _ACME in list_modules()
            assert "tokenizer" in list_modules()

    def test_bare_callable_skipped_in_catalog(self):
        """Resolvable but carries no metadata."""
        with temporary_registrations():
            register_module(_acme_definition())
            assert _ACME not in list_modules()

    def test_registered_module_with_mismatched_twins_raises(self):
        """Discovery refuses twins that disagree, as it does for a built-in."""
        sync_pipe = build_pipe_wrapper(name=_ACME, **_ACME_META)
        async_meta = {**_ACME_META, "is_async": True, "pollable": True}
        async_wrapper = build_pipe_wrapper(name=_ACME, **async_meta)
        async_pipe = cast("AsyncModuleWrapper", async_wrapper)
        definition = ModuleDefinition(
            name=_ACME, sync_pipe=sync_pipe, async_pipe=async_pipe
        )
        match = "inconsistent sync/async metadata"

        with temporary_registrations():
            register_module(definition)

            with pytest.raises(TypeError, match=match):
                list_module_metadata()

            with pytest.raises(TypeError, match=match):
                get_module_metadata(_ACME)

    def test_list_modules_filters_by_provider(self):
        with temporary_registrations():
            register_module(_acme_definition(name=_ACME, **_ACME_META))
            metadata = list_module_metadata(provider="acme")
            assert list_modules(provider="acme") == [_ACME]

        assert metadata[0].provider == "acme"

    def test_type_and_subtype_cannot_be_combined(self):
        with pytest.raises(ValueError, match="type and subtype cannot be combined"):
            list_modules(type="operator", subtype="composer")

    def test_primary_requires_subtype(self):
        with pytest.raises(ValueError, match="primary=True requires subtype"):
            list_modules(primary=True)


# processors are loopable (they transform a single item) except input, which prompts
# for interactive user input; operators and splitters cannot be embedded in a loop
LOOPABLE_MODULES = [
    pytest.param("dateformat", True, id="dateformat"),
    pytest.param("itembuilder", True, id="itembuilder"),
    pytest.param("input", False, id="input"),
    pytest.param("count", False, id="count"),
    pytest.param("split", False, id="split"),
]


class TestModuleMetadata:
    """Derived module metadata and its classification."""

    def test_operator_metadata(self):
        metadata = get_module_metadata("count")
        assert metadata is not None
        assert metadata.subtypes == {"aggregator", "composer"}
        assert metadata.has_sync
        assert metadata.has_async

    def test_processor_metadata(self):
        source = get_module_metadata("fetch")
        transformer = get_module_metadata("dateformat")
        assert source is not None
        assert transformer is not None

        assert source.type == "processor"
        assert source.subtype == "source"
        assert source.subtypes == {"source"}

        assert transformer.type == "processor"
        assert transformer.subtype == "transformer"
        assert transformer.subtypes == {"transformer"}

    def test_splitter_metadata(self):
        metadata = get_module_metadata("split")
        assert metadata is not None
        assert metadata.type == "splitter"
        assert metadata.subtype == "splitter"
        assert metadata.subtypes == {"splitter"}

    @pytest.mark.parametrize(("name", "loopable"), LOOPABLE_MODULES)
    def test_loopable_metadata(self, name: str, loopable: bool):
        metadata = get_module_metadata(name)
        assert metadata is not None
        assert metadata.loopable is loopable

    def test_operator_metadata_is_derived(self):
        @operator()
        def value_pipe(*args: Any, **kwargs: object) -> int:
            return 1

        @operator()
        def mapping_pipe(*args: Any, **kwargs: object) -> dict[str, int]:
            return {"count": 1}

        @operator()
        def stream_pipe(*args: Any, **kwargs: object) -> Iterator[dict[str, int]]:
            yield {"count": 1}

        @operator()
        def composition_key_pipe(
            *args, count_key=None, **kwargs
        ) -> dict[str, int] | Iterator[dict[str, int]]:
            return iter([{"count": 1}]) if count_key else {"count": 1}

        assert value_pipe.subtype == "aggregator"
        assert value_pipe.subtypes == {"aggregator"}

        assert mapping_pipe.subtype == "aggregator"
        assert mapping_pipe.subtypes == {"aggregator"}

        assert stream_pipe.subtype == "composer"
        assert stream_pipe.subtypes == {"composer"}

        assert composition_key_pipe.subtype == "aggregator"
        assert composition_key_pipe.subtypes == {"aggregator", "composer"}

    def test_builtin_metadata_provider(self):
        metadata = get_module_metadata("fetch")
        assert metadata is not None
        assert metadata.provider == "riko"

    def test_metadata_subtypes_are_frozen(self):
        metadata = get_module_metadata("fetch")
        assert metadata is not None

        assert isinstance(metadata.subtypes, frozenset)
        assert metadata.subtypes == {"source"}


def _create_wrapper(name: str, *, iscoro: bool, is_async: bool):
    """Decorate a fresh function with the given name/awaitability/explicit flag."""

    async def _coro(item, extraction, objconf, **kwargs) -> str:
        return str(item["content"]).upper()  # reuse-ok: _upper_content

    def _sync(item, extraction, objconf, **kwargs) -> str:
        return str(item["content"]).upper()  # reuse-ok: _upper_content

    fn = _coro if iscoro else _sync
    fn.__name__ = name
    decorate = processor(is_async=True) if is_async else processor()
    return decorate(fn)


def _record_test_flag(seen: list[object]):
    def record(item: Item, *args, **kwargs) -> str:
        seen.append(kwargs.get("test"))
        return "seen"

    return record


def _skip_marked(item: Item, *args, **kwargs) -> str:
    return "processed"


IS_ASYNC_CASES = [
    pytest.param("pipe", False, False, False, id="sync-pipe"),
    pytest.param("async_pipe", False, False, True, id="sync-async_pipe-name"),
    pytest.param("async_pipe", True, False, True, id="async_def-async_pipe"),
    pytest.param("shout", True, False, True, id="async_def-other-name"),
    pytest.param("shout", False, False, False, id="sync-other-name"),
    pytest.param("shout", False, True, True, id="explicit-required"),
    pytest.param("async_pipe", False, True, True, id="explicit-redundant-name"),
    pytest.param("shout", True, True, True, id="explicit-redundant-async"),
]


ASYNC_NAMED_PIPES = [
    pytest.param(True, False, "an async def", id="async_def"),
    pytest.param(False, True, "marked is_async=True", id="is_async=True"),
    pytest.param(True, True, "an async def", id="async_def+is_async=True"),
]


FOREIGN_OPTIONS = [
    pytest.param(processor, "embed", True, id="processor+embed"),
    pytest.param(operator, "skip_if", True, id="operator+skip_if"),
    pytest.param(splitter, "pollable", True, id="splitter+pollable"),
    pytest.param(splitter, "emit", True, id="splitter+emit"),
    pytest.param(splitter, "count", True, id="splitter+count"),
    pytest.param(splitter, "skip_if", True, id="splitter+skip_if"),
    pytest.param(splitter, "embed", True, id="splitter+embed"),
    pytest.param(processor, "count", "first", id="processor+count"),
    pytest.param(processor, "conf", "first", id="processor+conf"),
    pytest.param(processor, "bogus", "first", id="processor+bogus"),
    pytest.param(processor, "parse", True, id="processor+parse"),
    pytest.param(operator, "bogus", "first", id="operator+bogus"),
    pytest.param(operator, "resources", "first", id="operator+resources"),
    pytest.param(operator, "count", "first", id="operator+count"),
    pytest.param(operator, "embed", "first", id="operator+embed"),
    pytest.param(splitter, "bogus", "first", id="splitter+bogus"),
]


PROCESSOR_FOLD_CASES = [
    pytest.param({"count": "first", "emit": True}, [{"content": "a"}], id="first"),
    pytest.param(
        {"emit": True}, [{"content": "a"}, {"content": "b"}, {"content": "c"}], id="all"
    ),
    pytest.param(
        {"count": "first", "assign": "w", "emit": False},
        [{"title": "a b c", "w": {"content": "a"}}],
        id="assign-first",
    ),
]


ASSIGN_SHAPE_CASES = [
    pytest.param("a b", {}, list(AB_ROWS), id="many"),
    pytest.param("a", {}, [{"content": "a"}], id="one-is-a-list"),
    pytest.param("", {}, [], id="none-is-an-empty-list"),
    pytest.param("a b", {"count": "first"}, {"content": "a"}, id="first"),
    pytest.param("", {"count": "first"}, None, id="first-of-none-is-absent"),
]


IMPLICIT_FOLD_CASES = [
    pytest.param(
        {"emit": True},
        [{"content": "a"}, {"content": "b"}, {"content": "c"}, {"content": "d"}],
        id="all",
    ),
    pytest.param(
        {"count": "first", "emit": True},
        [{"content": "a"}, {"content": "c"}],
        id="first-per-item",
    ),
    pytest.param(
        {"count": "first", "assign": "w", "emit": False},
        [
            {"title": "a b", "w": {"content": "a"}},
            {"title": "c d", "w": {"content": "c"}},
        ],
        id="assign-first",
    ),
]


class TestProcessor:
    """A ``processor`` resolves its interface, keeps call flags, and skips items."""

    @pytest.mark.parametrize(("name", "iscoro", "is_async", "expected"), IS_ASYNC_CASES)
    def test_resolved_is_async(self, name, iscoro, is_async, expected):
        """
        Resolve ``is_async`` from the explicit flag, ``async def``, or the name.

        ``is_async`` marks which callable a pipe is (``pipe`` or ``async_pipe``),
        not whether the function is a coroutine, so it is only needed explicitly
        for a sync callable that serves as the ``async_pipe`` under another name.
        """
        assert (
            _create_wrapper(name, iscoro=iscoro, is_async=is_async).is_async is expected
        )

    def test_test_flag_reaches_every_item(self):
        seen: list[object] = []
        pipe = processor()(_record_test_flag(seen))
        list(pipe([{"a": 1}, {"a": 2}], test=True))
        assert seen == [True, True]

    def test_skip_if_passes_skipped_items_through(self):
        pipe = processor(skip_if=lambda item: "x" in item)(_skip_marked)
        result = list(pipe([{"x": 1}, {"y": 2}], assign="y"))
        assert result == [{"x": 1}, {"y": "processed"}]

    @pytest.mark.parametrize(("kwargs", "expected"), PROCESSOR_FOLD_CASES)
    def test_top_level_fold(self, kwargs, expected):
        item = {"title": "a b c"}
        result = tokenizer(item, conf=TOKENIZER_CONF, field="title", **kwargs)
        assert list(result) == expected

    @pytest.mark.parametrize(("kwargs", "expected"), IMPLICIT_FOLD_CASES)
    def test_stream_fold_per_item(self, kwargs, expected):
        result = tokenizer(iter(PARENTS), conf=TOKENIZER_CONF, field="title", **kwargs)
        assert list(result) == expected

    @pytest.mark.parametrize(("title", "kwargs", "expected"), ASSIGN_SHAPE_CASES)
    def test_assigned_stream_shape_depends_only_on_count(self, title, kwargs, expected):
        item = {"title": title}
        options = {"field": "title", "assign": "w", "emit": False, **kwargs}
        [result] = tokenizer(item, conf=TOKENIZER_CONF, **options)
        assert result.get("w") == expected
        assert ("w" in result) is (expected is not None)

    def test_emit_yields_a_result_before_reading_the_next(self):
        parts = PullLog({"part": index} for index in count())

        def gen_parts(item: Item, extraction, objconf, /, **kwargs):
            yield from parts

        pipe = processor()(gen_parts)
        assert next(pipe({"x": 1}, emit=True)) == {"part": 0}
        assert parts.pulled == ({"part": 0},)

    def test_mode_keyword_raises_pointing_at_describe_module(self):
        with pytest.raises(RemovedOptionError, match=r"'hash' module.*describe_mod"):
            list(hash_pipe([{"x": 1}], mode="describe"))

    @pytest.mark.parametrize(("iscoro", "is_async", "reason"), ASYNC_NAMED_PIPES)
    def test_async_named_pipe_raises(self, iscoro, is_async, reason):
        """A function named ``pipe`` that resolves async is a contradiction."""
        with pytest.raises(TypeError) as excinfo:
            _create_wrapper("pipe", iscoro=iscoro, is_async=is_async)

        message = str(excinfo.value)
        assert "'pipe' must be synchronous" in message
        assert "async_pipe" in message
        assert reason in message

    @pytest.mark.parametrize(("decorator", "option", "value"), FOREIGN_OPTIONS)
    def test_unsupported_option_raises(self, decorator, option, value):
        kwargs: dict[str, object] = {option: value}
        name = decorator.__name__

        with pytest.raises(
            TypeError, match=f"{name} modules do not support the '{option}'"
        ):
            decorator(**kwargs)


class TestAsyncProcessor:
    """An async ``processor`` keeps call flags and skips items."""

    @async_test
    async def test_async_test_flag_reaches_every_item(self):
        seen: list[object] = []
        async_pipe = processor(is_async=True)(_record_test_flag(seen))
        _ = [item async for item in async_pipe([{"a": 1}, {"a": 2}], test=True)]
        assert seen == [True, True]

    @async_test
    async def test_async_sync_iterable_streams_before_exhaustion(self):
        """Keep an unbounded sync iterable from being read whole up front."""
        pulled: list[int] = []

        def unbounded():
            for index in count():
                if index > 1000:
                    raise RuntimeError("the source was read past 1000 items")

                pulled.append(index)
                yield {"a": index}

        async_pipe = processor(is_async=True)(_record_test_flag([]))

        async with maybe_aclosing(async_pipe(unbounded(), test=True)) as stream:
            assert await anext(stream)
            assert len(pulled) <= DEF_CONCURRENCY_LIMIT

    @async_test
    async def test_async_skip_if_passes_skipped_items_through(self):
        async_pipe = processor(is_async=True, skip_if=lambda item: "x" in item)(
            _skip_marked
        )
        stream = async_pipe([{"x": 1}, {"y": 2}], assign="y")
        result = [item async for item in stream]
        assert result == [{"x": 1}, {"y": "processed"}]


class TestAsyncOperator:
    """
    A decorated async operator returns an ``AsyncIterator`` without awaiting.

    The wrapper call boundary must never expose ``Awaitable[AsyncIterator]``,
    whatever the parser's implementation style, and an async-generator source
    flows through it.
    """

    @async_test
    async def test_feed_source_through_timeout(self):
        async def feed():
            for x in range(3):
                yield {"x": x}

        result = timeout_async_pipe(feed(), conf={})
        assert [item async for item in result] == [{"x": 0}, {"x": 1}, {"x": 2}]

    @async_test
    async def test_feed_reaches_parser_as_async_iterator(self):
        received = {}

        @operator(is_async=True)
        async def async_pipe(stream, objconf, tuples, **kwargs):
            received["is_async"] = isinstance(stream, AsyncIterator)
            collected = [item async for item in stream]
            return iter(collected)

        async def feed():
            for x in range(3):
                yield {"content": x}

        result = async_pipe(feed())
        expected = [{"content": 0}, {"content": 1}, {"content": 2}]
        assert [item async for item in result] == expected
        assert received["is_async"] is True

    @async_test
    async def test_sync_parser_operator_returns_async_iterator(self):
        @operator(is_async=True)
        def async_pipe(stream, objconf, tuples, **kwargs):
            yield from stream

        async with maybe_aclosing(async_pipe(AB_ROWS)) as stream:
            assert isinstance(stream, AsyncIterator)
            assert not isawaitable(stream)
            assert await anext(stream) == {"content": "a"}

    @async_test
    async def test_legacy_coroutine_parser_operator_returns_async_iterator(self):
        @operator(is_async=True)
        async def async_pipe(stream, objconf, tuples, **kwargs):
            return iter(AB_ROWS)

        stream = async_pipe(AB_ROWS)
        assert isinstance(stream, AsyncIterator)
        assert not isawaitable(stream)
        assert [item async for item in stream] == list(AB_ROWS)


ENUM_MEMBER_NAMES = [
    pytest.param("fetch-page", None, "FETCH_PAGE", id="dash"),
    pytest.param("ms.autopilot.ensure", None, "MS_AUTOPILOT_ENSURE", id="dotted"),
    pytest.param("a--b..c", None, "A_B_C", id="repeated-separators"),
    pytest.param("fetch", "grab", "GRAB", id="override"),
]


class TestEnumMemberName:
    @pytest.mark.parametrize(("name", "override", "expected"), ENUM_MEMBER_NAMES)
    def test_enum_member_name(self, name, override, expected):
        assert enum_member_name(name, override=override) == expected


MEMBER_COLLISIONS = (
    pytest.param("my_mod", "my-mod", id="builtin"),
    pytest.param("example.my_mod", "example.my-mod", id="provider"),
)


def _exec_generated_names(*entries: NameEntry) -> dict:
    namespace: dict = {}
    exec(generate_module_names(*entries), namespace)
    return namespace


PROVIDER_CLASS_COLLISIONS = (
    pytest.param("modules.foo", "transform", "Modules", id="flat-class"),
    pytest.param("sources.bar", "source", "Sources", id="category-class"),
)


class TestGenerateModuleNames:
    def test_generation_is_order_independent(self):
        entries = list(gen_catalog_entries())
        assert generate_module_names(*entries) == generate_module_names(
            *reversed(entries)
        )

    def test_enum_name_override_resolves_collision(self):
        entries = [
            NameEntry(name="my_mod", category="transform"),
            NameEntry(name="my-mod", category="transform", enum_name="my_mod_alt"),
        ]
        transforms = _exec_generated_names(*entries)["Transforms"]

        assert transforms.MY_MOD_ALT.value == "my-mod"
        assert transforms.MY_MOD.value == "my_mod"

    def test_provider_namespace_flattens(self):
        builtin = NameEntry(name="fetch", category="source")
        entry = NameEntry(name="microsoft.autopilot.ensure", category="transform")
        namespace = _exec_generated_names(builtin, entry)
        provider = namespace["Microsoft"]
        modules = namespace["Modules"]

        assert entry.provider == "microsoft"
        assert entry.class_name == "Microsoft"
        assert entry.member == "AUTOPILOT_ENSURE"
        assert entry.alias == "MICROSOFT_AUTOPILOT_ENSURE"
        assert provider.AUTOPILOT_ENSURE.value == "microsoft.autopilot.ensure"
        assert modules.MICROSOFT_AUTOPILOT_ENSURE is provider.AUTOPILOT_ENSURE
        assert "AUTOPILOT_ENSURE" not in namespace["Transforms"].__members__

    @pytest.mark.parametrize(("first", "second"), MEMBER_COLLISIONS)
    def test_member_collision_fails_with_diagnostic(self, first, second):
        entries = [
            NameEntry(name=first, category="transform"),
            NameEntry(name=second, category="transform"),
        ]

        with pytest.raises(ValueError, match="enum_name") as excinfo:
            generate_module_names(*entries)

        assert repr(first) in str(excinfo.value)
        assert repr(second) in str(excinfo.value)

    def test_providers_normalizing_alike_fail(self):
        first = NameEntry(name="foo-bar.x", category="transform")
        second = NameEntry(name="foo_bar.y", category="transform")

        with pytest.raises(ValueError, match="'foo-bar' and 'foo_bar'"):
            generate_module_names(first, second)

    @pytest.mark.parametrize(
        ("name", "category", "class_name"), PROVIDER_CLASS_COLLISIONS
    )
    def test_provider_class_collision_fails(self, name, category, class_name):
        builtin = NameEntry(name="fetch", category="source")
        entry = NameEntry(name=name, category=category)

        with pytest.raises(ValueError, match="provider") as excinfo:
            generate_module_names(builtin, entry)

        assert repr(name) in str(excinfo.value)
        assert repr(class_name) in str(excinfo.value)
