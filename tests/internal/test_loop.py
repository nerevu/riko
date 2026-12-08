# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the loop module's embeds, folds, and closing."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from typing import TYPE_CHECKING

import pytest

from riko.bado._aiterutils import maybe_aclosing
from riko.bado._backend import async_sleep
from riko.modules import count as count_module
from riko.modules.loop import async_pipe as async_loop
from riko.modules.loop import pipe as loop
from riko.modules.strconcat import pipe as strconcat
from riko.modules.tokenizer import async_pipe as async_tok
from riko.modules.tokenizer import pipe as tokenizer
from riko.runtime._workflow_pipes import workflow
from riko.types.modules import StrconcatRawConf
from tests import async_test, skipif_sync
from tests._lifecycle import (
    PARENTS,
    TOKENIZER_CONF,
    build_async_lazy_embed,
    build_lazy_embed,
    gen_lazy_child,
)
from tests._streams import PullLog

if TYPE_CHECKING:
    from riko.definitions._context import Context
    from riko.types._streams import AsyncStream, Item, Stream
    from riko.types._wrappers import SyncOperatorWrapperOutput


def _sync_subpipe(item: Item, context: Context | None = None, **_) -> Stream:
    title = str(item.get("title", ""))
    return iter([{"content": title.upper()}, {"content": title[::-1]}])


_SYNC_SUBPIPE = workflow()(_sync_subpipe)


async def _async_subpipe(item: Item, context: Context | None = None, **_) -> Stream:
    title = str(item.get("title", ""))
    return iter([{"content": title.upper()}, {"content": title[::-1]}])


_ASYNC_SUBPIPE = workflow()(_async_subpipe)
SUBPIPE_PARENTS = [{"title": "ab"}, {"title": "cd"}]


def _tokenizer_loop(
    source: Stream, field="title", **kwargs
) -> SyncOperatorWrapperOutput:
    return loop(source, embed=tokenizer, conf=TOKENIZER_CONF, field=field, **kwargs)


def _custom_embed(item=None, **_):
    return iter([{"content": "x"}])


LOOP_FOLD_CASES = [
    pytest.param(
        {"count": "all", "emit": True},
        [{"content": "a"}, {"content": "b"}, {"content": "c"}, {"content": "d"}],
        id="emit-all",
    ),
    pytest.param(
        {"count": "first", "emit": True},
        [{"content": "a"}, {"content": "c"}],
        id="emit-first",
    ),
    pytest.param(
        {"count": "first", "assign": "first", "emit": False},
        [
            {"title": "a b", "first": {"content": "a"}},
            {"title": "c d", "first": {"content": "c"}},
        ],
        id="assign-first",
    ),
    pytest.param(
        {"count": "all", "assign": "x", "emit": False},
        [
            {"title": "a b", "x": {"content": "a"}},
            {"title": "a b", "x": {"content": "b"}},
            {"title": "c d", "x": {"content": "c"}},
            {"title": "c d", "x": {"content": "d"}},
        ],
        id="assign-all",
    ),
]

SUBPIPE_FOLD_CASES = [
    pytest.param(
        {"count": "all", "emit": True},
        [{"content": "AB"}, {"content": "ba"}, {"content": "CD"}, {"content": "dc"}],
        id="emit-all",
    ),
    pytest.param(
        {"count": "first", "emit": True},
        [{"content": "AB"}, {"content": "CD"}],
        id="emit-first",
    ),
    pytest.param(
        {"count": "first", "assign": "up", "emit": False},
        [
            {"title": "ab", "up": {"content": "AB"}},
            {"title": "cd", "up": {"content": "CD"}},
        ],
        id="assign-first",
    ),
]

ASYNC_SUBPIPE_FOLD_CASES = [SUBPIPE_FOLD_CASES[0], SUBPIPE_FOLD_CASES[2]]

UNEMBEDDABLE = [
    pytest.param(_custom_embed, "Custom embedded modules", id="custom"),
    pytest.param(count_module.pipe, "count is not loopable", id="not-loopable"),
    pytest.param("count", "No embedded module provided", id="not-a-module"),
]

NON_MODULE_EMBEDS = [pytest.param("count", id="string-embed")]


class TestLoop:
    """
    The explicit loop runs its embed once per parent and folds against that parent.

    ``embed`` is the sub-pipe callable and ``conf`` its own conf; ``count``,
    ``emit``, ``assign``, and ``field`` are top-level kwargs. Every stream has at
    least two parents, since one parent cannot expose a global-vs-per-parent
    ``count`` gap.
    """

    def test_loop_prepares_embed_once_per_stream(self, monkeypatch):
        prepares: list[object] = []
        prepare = tokenizer.prepare
        spy = lambda *a, **k: prepares.append(k) or prepare(*a, **k)
        monkeypatch.setattr(tokenizer, "prepare", spy)
        result = _tokenizer_loop(iter(PARENTS), emit=True)
        assert list(result) == [
            {"content": "a"},
            {"content": "b"},
            {"content": "c"},
            {"content": "d"},
        ]
        assert len(prepares) == 1

    @pytest.mark.parametrize(("kwargs", "expected"), LOOP_FOLD_CASES)
    def test_loop_fold(self, kwargs, expected):
        result = _tokenizer_loop(iter(PARENTS), **kwargs)
        assert list(result) == expected

    def test_loop_zero_results_emit_skips_parent(self):
        parents = iter([{"title": ""}, {"title": "x y"}])
        result = _tokenizer_loop(parents, count="all", emit=True)
        assert list(result) == [{"content": "x"}, {"content": "y"}]

    def test_loop_zero_results_assign_preserves_parent(self):
        parents = iter([{"title": ""}, {"title": "x y"}])
        result = _tokenizer_loop(parents, count="all", assign="w", emit=False)
        assert list(result) == [
            {"title": ""},
            {"title": "x y", "w": {"content": "x"}},
            {"title": "x y", "w": {"content": "y"}},
        ]

    def test_loop_level_field_selects_child_input(self):
        parents = iter([{"title": "a b", "alt": "x y"}])
        result = _tokenizer_loop(parents, field="alt", count="all", emit=True)
        assert list(result) == [{"content": "x"}, {"content": "y"}]

    def test_loop_dynamic_conf_resolves_per_parent(self):
        parents = iter([{"title": "aa"}, {"title": "bb"}])
        conf = StrconcatRawConf(
            {
                "part": [
                    {"type": "text", "subkey": "title"},
                    {"type": "text", "value": "!"},
                ]
            }
        )
        result = loop(parents, embed=strconcat, conf=conf, count="all", emit=True)
        assert list(result) == ["aa!", "bb!"]

    @pytest.mark.parametrize(("kwargs", "expected"), SUBPIPE_FOLD_CASES)
    def test_subpipe_fold_per_parent(self, kwargs, expected):
        result = loop(iter(SUBPIPE_PARENTS), embed=_SYNC_SUBPIPE, **kwargs)
        assert list(result) == expected

    def test_subpipe_count_first_is_lazy_and_closes_child(self):
        produced: list[int] = []
        closed: list[str] = []
        embed = build_lazy_embed(produced, closed)
        parents = [{"title": "a"}, {"title": "b"}]
        result = loop(iter(parents), embed=embed, count="first", emit=True)

        assert list(result) == [{"content": "a0"}, {"content": "b0"}]
        assert produced == [0, 0]
        assert closed == ["a", "b"]

    def test_closing_the_loop_closes_the_running_child(self):
        # Not a generator, so only an explicit close can end it.
        closed: list[str] = []

        class Child:
            def __init__(self, tag: str) -> None:
                self.tag, self.index = tag, 0

            def __iter__(self) -> Child:
                return self

            def __next__(self) -> Item:
                self.index += 1
                return {"content": f"{self.tag}{self.index}"}

            def close(self) -> None:
                closed.append(self.tag)

        def _sub(item, context=None, **_):
            return Child(str(item["title"]))

        parents = [{"title": "a"}, {"title": "b"}]
        stream = loop(iter(parents), embed=workflow()(_sub), count="all", emit=True)

        assert isinstance(stream, Generator)
        assert next(stream) == {"content": "a1"}
        stream.close()
        assert closed == ["a"]

    @pytest.mark.parametrize(("embed", "message"), UNEMBEDDABLE)
    def test_unembeddable_embed_passes_parents_through(self, embed, message, caplog):
        result = loop(iter(PARENTS), embed=embed)

        assert list(result) == PARENTS
        assert any(message in r.message for r in caplog.records)

    @pytest.mark.parametrize("embed", NON_MODULE_EMBEDS)
    def test_non_loop_operator_ignores_a_non_module_embed(self, embed, caplog):
        result = count_module.pipe(iter(PARENTS), embed=embed)

        assert list(result) == [{"count": 2}]
        assert not any("No embedded module" in r.message for r in caplog.records)


@skipif_sync
class TestAsyncLoop:
    """Async loop preserves the sync per-parent fold and laziness contract."""

    @pytest.mark.parametrize(("kwargs", "expected"), LOOP_FOLD_CASES)
    @pytest.mark.anyio
    async def test_fold_per_parent(self, kwargs, expected):
        stream = async_loop(
            iter(PARENTS), embed=async_tok, conf=TOKENIZER_CONF, field="title", **kwargs
        )
        result = [item async for item in stream]
        assert result == expected

    @pytest.mark.anyio
    async def test_prepares_embed_once_per_stream(self, monkeypatch):
        prepares: list[object] = []
        prepare = async_tok.prepare
        spy = lambda *a, **k: prepares.append(k) or prepare(*a, **k)
        monkeypatch.setattr(async_tok, "prepare", spy)
        stream = async_loop(
            iter(PARENTS),
            embed=async_tok,
            conf=TOKENIZER_CONF,
            field="title",
            emit=True,
        )
        result = [item async for item in stream]
        assert len(result) == 4
        assert len(prepares) == 1

    @pytest.mark.anyio
    async def test_async_loop_is_lazy_and_ordered(self):
        source = PullLog(PARENTS)
        stream = async_loop(
            source,
            embed=async_tok,
            conf=TOKENIZER_CONF,
            field="title",
            count="all",
            emit=True,
        )

        async with maybe_aclosing(stream):
            first = await anext(stream)

        assert first == {"content": "a"}
        assert source.pulled == tuple(PARENTS[:1])

    @pytest.mark.parametrize(("kwargs", "expected"), ASYNC_SUBPIPE_FOLD_CASES)
    @pytest.mark.anyio
    async def test_subpipe_fold_per_parent(self, kwargs, expected):
        stream = async_loop(iter(SUBPIPE_PARENTS), embed=_ASYNC_SUBPIPE, **kwargs)
        result = [item async for item in stream]
        assert result == expected

    @pytest.mark.anyio
    async def test_subpipe_count_first_is_lazy_and_closes_child(self):
        produced: list[int] = []
        closed: list[str] = []

        async def _sub(item, context=None, **_):
            return gen_lazy_child(str(item["title"]), produced, closed)

        stream = async_loop(
            iter([{"title": "a"}, {"title": "b"}]),
            embed=workflow()(_sub),
            count="first",
            emit=True,
        )

        result = [item async for item in stream]
        assert result == [{"content": "a0"}, {"content": "b0"}]
        assert produced == [0, 0]
        assert closed == ["a", "b"]

    @async_test
    async def test_closing_the_loop_closes_the_running_child(self):
        closed: list[str] = []
        embed = build_async_lazy_embed([], closed)
        stream = async_loop(
            iter([{"title": "a"}, {"title": "b"}]), embed=embed, emit=True
        )

        assert isinstance(stream, AsyncGenerator)
        assert await anext(stream) == {"content": "a0"}
        await stream.aclose()
        assert closed == ["a"]

    @pytest.mark.parametrize(("embed", "message"), UNEMBEDDABLE)
    @pytest.mark.anyio
    async def test_unembeddable_embed_passes_parents_through(
        self, embed, message, caplog
    ):
        stream = async_loop(iter(PARENTS), embed=embed)

        assert [item async for item in stream] == PARENTS
        assert any(message in r.message for r in caplog.records)

    @pytest.mark.parametrize("embed", NON_MODULE_EMBEDS)
    @async_test
    async def test_non_loop_operator_ignores_a_non_module_embed(self, embed, caplog):
        stream = count_module.async_pipe(iter(PARENTS), embed=embed)

        assert [item async for item in stream] == [{"count": 2}]
        assert not any("No embedded module" in r.message for r in caplog.records)

    @pytest.mark.xfail(
        strict=True,
        raises=RuntimeError,
        reason="streaming an endless async input through the async loop is not yet "
        "implemented: it reads the whole input before running the embed",
    )
    @async_test
    async def test_async_loop_yields_from_an_endless_source(self) -> None:
        """
        Loop yields its first item without draining its source.

        The source raises once it is pulled past a guard, so a draining loop fails
        instead of running forever.
        """
        pulled: list[int] = []

        async def source() -> AsyncStream:
            for i in range(10_000):
                if len(pulled) >= 100:
                    raise RuntimeError("the source was read past its guard")

                pulled.append(i)
                await async_sleep(0)
                yield {"title": f"a{i} b"}

        stream = async_loop(
            source(), embed=async_tok, conf=TOKENIZER_CONF, field="title"
        )
        assert await anext(stream) == {"content": "a0"}
