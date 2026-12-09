# vim: sw=4:ts=4:expandtab
"""Provides public tests that every module closes what it opens or holds."""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import AbstractContextManager, closing, nullcontext
from importlib import import_module
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable
from urllib.request import Request, urlopen

import pytest
import requests
from requests import HTTPError

from riko.bado._aiterutils import maybe_aclosing
from riko.bado._util import as_awaitable
from riko.base._paths import get_path
from riko.modules._metadata import list_modules
from riko.modules.join import async_pipe as async_join_pipe
from riko.modules.join import pipe as join_pipe
from riko.modules.loop import async_pipe as async_loop_pipe
from riko.modules.loop import pipe as loop_pipe
from riko.modules.union import async_pipe as async_union_pipe
from riko.modules.union import pipe as union_pipe
from riko.runtime._workflow_pipes import workflow
from tests import async_test
from tests._execution import AsyncRecordingBranch, RecordingBranch
from tests._loopback import loopback_url

if TYPE_CHECKING:
    from collections.abc import Callable

    from riko.types._streams import Item

type Exit = Literal["early", "error"]
type Build = Callable[[list[str], bool, bool], object]

_ASYNC_OPENS = {"csv", "fetchdata", "fetchtable", "fetchtext", "xpathfetchpage"}
_GBP = {"content": "GBP"}
_HELD = "held"
_ITEMS = {"path": "value.items"}
_TITLE = {"start": "<title>", "end": "</title>"}
_XPATH = {"xpath": "/rss/channel/item"}
_HELD_ITEMS = 3
_OPENS = {
    "csv",
    "exchangerate",
    "feedautodiscovery",
    "fetch",
    "fetchdata",
    "fetchpage",
    "fetchsitefeed",
    "fetchtable",
    "fetchtext",
    "write",
    "xpathfetchpage",
}
_HOLDS = {"join", "loop", "receive", "send", "split", "union"}
_NEITHER = {
    "aggregate",
    "count",
    "currencyformat",
    "datebuilder",
    "dateformat",
    "filter",
    "forever",
    "geolocate",
    "hash",
    "input",
    "itembuilder",
    "refind",
    "regex",
    "rename",
    "reverse",
    "rssitembuilder",
    "simplemath",
    "slugify",
    "sort",
    "strconcat",
    "strfind",
    "strreplace",
    "strtransform",
    "subelement",
    "substr",
    "sum",
    "tail",
    "timeout",
    "tokenizer",
    "truncate",
    "typecast",
    "udf",
    "uniq",
    "urlbuilder",
    "urlparse",
}
_UNOBSERVED = {
    "write": "it writes through a write session, whose close the write tests own",
    "split": "its branches share the caller's own input, which it does not hold",
    "send": "it publishes to named receivers and holds no stream of its own",
    "receive": "its subscription lives in the shared hub, which the hub tests own",
}
_HELD_INPUT_XFAIL = pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Feed-native streaming for this operator is not yet implemented: closing "
    "or failing it leaves a second input the caller still holds open",
)


@runtime_checkable
class _ClosableStream(Protocol):
    """A synchronous stream its caller can close."""

    def __iter__(self) -> Iterator[Item]: ...

    def __next__(self) -> Item: ...

    def close(self) -> None: ...


def _gen_held_items(fail: bool) -> Iterator[Item]:
    yield {"content": "1"}

    if fail:
        raise ValueError(_HELD)

    yield from ({"content": str(i)} for i in range(2, _HELD_ITEMS + 1))


def _build_child(
    events: list[str], fail: bool, is_async: bool, tag: str = _HELD
) -> RecordingBranch:
    branch = AsyncRecordingBranch if is_async else RecordingBranch
    return branch(_gen_held_items(fail), events, tag)


def _build_loop(events: list[str], fail: bool, is_async: bool) -> object:
    parents = iter([{"title": _HELD}, {"title": "next"}])

    if is_async:

        async def _asub(item, context=None, **_):
            return _build_child(events, fail, True, str(item["title"]))

        embed = workflow()(_asub)
        stream = async_loop_pipe(parents, embed=embed, count="all", emit=True)
    else:

        def _sub(item, context=None, **_):
            return _build_child(events, fail, False, str(item["title"]))

        stream = loop_pipe(parents, embed=workflow()(_sub), count="all", emit=True)

    return stream


def _build_join(events: list[str], fail: bool, is_async: bool) -> object:
    pipe = async_join_pipe if is_async else join_pipe
    other = _build_child(events, fail, is_async)
    return pipe(iter([{"content": "a"}, {"content": "b"}]), other=other)


def _build_union(events: list[str], fail: bool, is_async: bool) -> object:
    pipe = async_union_pipe if is_async else union_pipe
    others = [_build_child(events, fail, is_async)]
    return pipe(iter([{"content": "a"}]), others=others)


def _consume(stream: object, exit: Exit) -> None:
    assert isinstance(stream, _ClosableStream)

    with closing(stream):
        if exit == "early":
            next(stream)
        else:
            list(stream)


async def _aconsume(stream: object, exit: Exit) -> None:
    resolved = await as_awaitable(stream)

    if isinstance(resolved, AsyncIterator):
        async with maybe_aclosing(resolved):
            if exit == "early":
                await anext(resolved)
            else:
                async for _ in resolved:
                    pass
    else:
        _consume(resolved, exit)


def _raises(exit: Exit) -> AbstractContextManager[object]:
    return pytest.raises(ValueError, match=_HELD) if exit == "error" else nullcontext()


def _is_closed(handle: object) -> bool:
    raw = handle.raw if isinstance(handle, requests.Response) else handle
    return bool(getattr(raw, "closed", False))


def _build_stream(
    name: str, item: Item | None, conf: dict[str, object], url: str
) -> _ClosableStream:
    pipe = import_module(f"riko.modules.{name}").pipe
    conf = {**conf, "url": url}
    stream = pipe(conf=conf) if item is None else pipe(item, conf=conf)
    assert isinstance(stream, _ClosableStream)
    return stream


class _RecordedOpen:
    """Wraps a module's awaitable URL open and records the handle it yields."""

    def __init__(self, inner: Awaitable[object], handles: list[object]) -> None:
        self.inner, self.handles = inner, handles

    def __await__(self):
        handle = yield from self.inner.__await__()
        self.handles.append(handle)
        return handle


@pytest.fixture
def opened(monkeypatch) -> list[object]:
    """Records every HTTP response and local file handle a synchronous module opens."""
    handles: list[object] = []
    get = requests.get

    def _get(
        url: str,
        *,
        params: dict[str, str],
        headers: dict[str, str],
        stream: bool,
        timeout: float | None,
    ) -> requests.Response:
        response = get(
            url, params=params, headers=headers, stream=stream, timeout=timeout
        )
        handles.append(response)
        return response

    def _urlopen(request: Request, timeout: float | None = None) -> object:
        handle = urlopen(request, timeout=timeout)  # noqa: S310
        handles.append(handle)
        return handle

    monkeypatch.setattr(requests, "get", _get)
    monkeypatch.setattr("riko.io._sync.urlopen", _urlopen)
    return handles


OPENS_ROWS = [
    pytest.param("csv", "spreadsheet.csv", {}, None, id="csv"),
    pytest.param("exchangerate", "quote.json", {}, _GBP, id="exchangerate"),
    pytest.param("feedautodiscovery", "bbc.html", {}, None, id="feedautodiscovery"),
    pytest.param("fetch", "feed.xml", {}, None, id="fetch"),
    pytest.param("fetchdata", "gigs.json", _ITEMS, None, id="fetchdata"),
    pytest.param("fetchpage", "cnn.html", _TITLE, None, id="fetchpage"),
    pytest.param("fetchsitefeed", "bbc.html", {}, None, id="fetchsitefeed"),
    pytest.param("fetchtable", "spreadsheet.csv", {}, None, id="fetchtable"),
    pytest.param("fetchtext", "lorem.txt", {}, None, id="fetchtext"),
    pytest.param("xpathfetchpage", "ouseful.xml", _XPATH, None, id="xpathfetchpage"),
]

ASYNC_OPENS_ROWS = [row for row in OPENS_ROWS if row.id in _ASYNC_OPENS]

HOLDS_ROWS = [
    pytest.param(_build_loop, id="loop"),
    pytest.param(_build_join, id="join", marks=_HELD_INPUT_XFAIL),
    pytest.param(_build_union, id="union", marks=_HELD_INPUT_XFAIL),
]


class TestModuleClose:
    """
    Every module closes what it owns, however its stream ends.

    A module that opens a file or URL, or holds an embed or a second input, closes it
    when its stream closes early, closes unread, or fails. Every module is classified,
    so a new one fails the group check until it is, and every module that opens or
    holds something has rows below or a stated reason it has none.
    """

    def test_every_module_is_in_exactly_one_group(self):
        groups = Counter([*_OPENS, *_HOLDS, *_NEITHER])
        assert groups == Counter(list_modules())

    def test_every_owning_module_has_rows_or_a_reason(self):
        names = {str(row.values[0]) for row in OPENS_ROWS}
        names |= {str(row.id) for row in HOLDS_ROWS}
        assert sorted(names | _UNOBSERVED.keys()) == sorted(_OPENS | _HOLDS)

    @pytest.mark.parametrize(("name", "path", "conf", "item"), OPENS_ROWS)
    def test_closing_early_closes_what_the_module_opened(
        self, opened, name, path, conf, item
    ):
        stream = _build_stream(name, item, conf, get_path(path))
        _consume(stream, "early")

        assert opened
        assert all(map(_is_closed, opened))

    @pytest.mark.parametrize(("name", "path", "conf", "item"), OPENS_ROWS)
    def test_closing_unread_opens_nothing(self, opened, name, path, conf, item):
        stream = _build_stream(name, item, conf, get_path(path))
        stream.close()

        assert opened == []

    @pytest.mark.simulated_network
    @pytest.mark.parametrize(("name", "path", "conf", "item"), OPENS_ROWS)
    def test_an_error_closes_what_the_module_opened(
        self, opened, name, path, conf, item
    ):
        with loopback_url(path, status=404) as url, pytest.raises(HTTPError):
            list(_build_stream(name, item, conf, url))

        assert [_is_closed(handle) for handle in opened] == [True]

    @pytest.mark.parametrize("exit", ["early", "unread"])
    @pytest.mark.parametrize(("name", "path", "conf", "item"), ASYNC_OPENS_ROWS)
    @async_test
    async def test_closing_async_closes_what_the_module_opened(
        self, monkeypatch, name, path, conf, item, exit
    ):
        handles: list[object] = []
        module = import_module(f"riko.modules.{name}")
        url_open = module.async_url_open
        spy = lambda *a, **k: _RecordedOpen(url_open(*a, **k), handles)
        monkeypatch.setattr(module, "async_url_open", spy)
        stream = await as_awaitable(
            module.async_pipe(conf={**conf, "url": get_path(path)})
        )

        with closing(stream):
            if exit == "early":
                next(stream)

        assert [_is_closed(handle) for handle in handles] == [True]

    @pytest.mark.parametrize("exit", ["early", "error"])
    @pytest.mark.parametrize("build", HOLDS_ROWS)
    def test_a_module_closes_what_it_holds(self, build, exit):
        events: list[str] = []
        stream = build(events, exit == "error", False)

        with _raises(exit):
            _consume(stream, exit)

        assert [e for e in events if e.endswith("-close")] == [f"{_HELD}-close"]

    @pytest.mark.parametrize("exit", ["early", "error"])
    @pytest.mark.parametrize("build", HOLDS_ROWS)
    @async_test
    async def test_an_async_module_closes_what_it_holds(self, build, exit):
        events: list[str] = []
        stream = build(events, exit == "error", True)

        with _raises(exit):
            await _aconsume(stream, exit)

        assert [e for e in events if e.endswith("-close")] == [f"{_HELD}-close"]
