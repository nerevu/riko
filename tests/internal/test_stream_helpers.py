# vim: sw=4:ts=4:expandtab
"""Provides internal tests for mapping, merging, and closing streams."""

from __future__ import annotations

import gc
import threading
import warnings
from asyncio import CancelledError
from contextlib import nullcontext
from functools import partial
from inspect import iscoroutinefunction
from math import inf
from operator import methodcaller
from time import perf_counter, sleep
from typing import TYPE_CHECKING, Self
from unittest.mock import ANY, patch

import pytest

from riko.bado import as_async, async_chain, run
from riko.bado._async_tee import AsyncTee
from riko.bado._backend import (
    BrokenResourceError,
    CancelScope,
    CapacityLimiter,
    Event,
    Semaphore,
    async_sleep,
    create_task_group,
    fail_after,
    get_cancelled_exc_class,
    lowlevel,
)
from riko.bado._backend import asyncify as backend_asyncify
from riko.bado._concurrent import (
    _HostedFlatMap,
    async_flat_map,
    async_flat_map_unordered,
    async_map,
    async_map_stream,
    async_merge,
)
from riko.bado._fan_in import FanInBranch, build_fan_in
from riko.bado._util import (
    as_awaitable,
    async_partial,
    async_return,
    asyncify,
    gather_results,
    maybe_async,
    syncify,
)
from riko.bado.itertools import (
    aauto_close,
    aislice,
    alist,
    amap,
    async_iter,
    async_reduce,
    coop_reduce,
)
from riko.base._exceptions import CancelledCallError, InvalidPipelineError
from riko.base._guards import is_async_callable
from riko.base._iterutils import auto_close, maybe_closing
from riko.base._sentinels import MISSING
from riko.definitions._pipeline_definition import PipelineDefinition
from riko.execution._adapt import to_sync
from riko.runtime._pipeline import Pipeline
from riko.runtime._resolver import dispatcher
from riko.runtime._run import _PipelineStream
from riko.types._io import require_closer
from tests import X_ROWS, async_test, skipif_sync
from tests._resources import AsyncConnection, Connection
from tests._streams import (
    AcloseOnlyClosable,
    BrokenClosable,
    Closable,
    aclose_each,
    gen_items,
    refuse_start,
)

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Awaitable,
        Callable,
        Iterable,
        Iterator,
    )
    from contextlib import AbstractAsyncContextManager

    from riko.bado._concurrent import StartSoon
    from riko.types._streams import AnyIterable
    from riko.types._wrappers import AsyncFunc


async def _double(x: int) -> int:
    return x * 2


def _hosted_unordered[T, S](
    func: Callable[[T], Awaitable[S]], source: AnyIterable[T], **kwargs
) -> AbstractAsyncContextManager[AsyncIterator[S]]:
    return async_map_stream(func, source, ordered=False, **kwargs)


async def _collect[T](hosted: AbstractAsyncContextManager[AsyncIterator[T]]) -> list[T]:
    async with hosted as stream:
        return await alist(stream)


_MAP = partial(_hosted_unordered, _double, range(3))
_ORDERED = partial(async_map_stream, _double, range(3))
_MERGE = partial(async_merge, [])
_HELPERS = ("has_open_resource", "warn_unclosed")
_ITERUTILS = "riko.base._iterutils"
_HELPER_WARNINGS = ("riko.base._iterutils.warnings",)
_SLOTS = "must be an integer"
_CLEANUP_CUT_SHORT = pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="letting a stopped source finish an awaiting cleanup is not yet implemented",
)


def _as_async_from_sync(source: Closable) -> AsyncIterator[int]:
    return as_async(auto_close(iter(()), source))


OWNING_ADAPTERS = [
    pytest.param(partial(amap, str), id="amap"),
    pytest.param(async_iter, id="async_iter"),
    pytest.param(_as_async_from_sync, id="as_async-sync-source"),
    pytest.param(partial(aislice, stop=2), id="aislice"),
]


async def _agen_tracked(closes: list[str]) -> AsyncIterator[int]:
    try:
        for value in (1, 2):
            yield value
    finally:
        closes.append("agen")


def _gen_endless_sources(closes: list[str]) -> Iterator[AsyncIterator[int]]:
    try:
        while True:
            yield _agen_tracked(closes)
    finally:
        closes.append("outer")


async def _agen_sources(closes: list[str]) -> AsyncIterator[AnyIterable[int]]:
    try:
        yield _agen_tracked(closes)
        yield [3]
    finally:
        closes.append("outer")


async def _cancelled_call(_: int) -> int:
    raise get_cancelled_exc_class()


async def _gen_then_cancelled(received: Event) -> AsyncIterator[int]:
    """Yields one item, then is cancelled from within once the reader has it."""
    yield 1
    await received.wait()
    raise get_cancelled_exc_class()


# Each mapper over a call whose own awaited operation is cancelled: eager, ordered, and
# completion order.
CANCELLED_CALLS = [
    pytest.param(lambda func: async_map(func, [1]), id="eager"),
    pytest.param(lambda func: _collect(async_map_stream(func, [1])), id="ordered"),
    pytest.param(lambda func: _collect(_hosted_unordered(func, [1])), id="unordered"),
]
# Each stream over a source whose own awaited operation is cancelled.
CANCELLED_SOURCES = [
    pytest.param(partial(_hosted_unordered, _double, limit=1), id="map"),
    pytest.param(partial(_hosted_unordered, _double, limit=inf), id="map-unlimited"),
    pytest.param(partial(async_map_stream, _double, limit=1), id="ordered"),
    pytest.param(lambda source: async_merge([source], limit=1), id="merge"),
]


class TestAsyncMap:
    @pytest.mark.parametrize("build", CANCELLED_SOURCES)
    @async_test
    async def test_a_source_cancelled_from_within_raises_instead_of_ending(self, build):
        received, results = Event(), []

        async def collect() -> None:
            async with build(_gen_then_cancelled(received)) as stream:
                async for result in stream:
                    results.append(result)
                    received.set()

        with fail_after(1), pytest.raises(CancelledCallError):
            await collect()

        assert len(results) == 1

    @async_test
    async def test_a_missing_result_keeps_its_slot(self):
        """A function returning the missing sentinel still gets its slot."""

        async def missing(_):
            return MISSING

        assert await async_map(missing, [1, 2]) == [MISSING, MISSING]

    @async_test
    async def test_amap_failure_closes_its_source(self):
        closes = []

        def fail(_):
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            await anext(amap(fail, _agen_tracked(closes)))

        assert closes == ["agen"]

    @pytest.mark.parametrize("adapt", OWNING_ADAPTERS)
    @async_test
    async def test_closing_before_the_first_read_closes_the_source_once(self, adapt):
        closes = []
        stream = adapt(Closable("source", closes))
        await stream.aclose()
        await stream.aclose()
        assert closes == ["source"]

    @async_test
    async def test_closing_a_chain_closes_the_iterable_it_is_reading(self):
        closes: list[str] = []
        stream = async_chain([0], _agen_tracked(closes))
        await anext(stream)
        await anext(stream)
        await stream.aclose()
        assert closes == ["agen"]

    @async_test
    async def test_a_chain_reads_an_endless_outer_lazily_and_closes_it(self):
        closes: list[str] = []
        stream = async_chain.from_iterable(_gen_endless_sources(closes))
        assert [await anext(stream) for _ in range(3)] == [1, 2, 1]
        await stream.aclose()
        assert closes == ["agen", "agen", "outer"]

    @async_test
    async def test_closing_a_chain_closes_its_async_outer_and_the_inner_read(self):
        closes: list[str] = []
        stream = async_chain.from_iterable(_agen_sources(closes))
        await anext(stream)
        await stream.aclose()
        assert closes == ["agen", "outer"]

    @pytest.mark.parametrize("gather", CANCELLED_CALLS)
    @async_test
    async def test_a_call_cancelled_from_within_raises_instead_of_dropping(
        self, gather
    ):
        with fail_after(1), pytest.raises(CancelledCallError):
            await gather(_cancelled_call)


REDUCERS = [
    pytest.param(coop_reduce, id="coop"),
    pytest.param(async_reduce, id="async"),
]


class TestAsyncReduce:
    @pytest.mark.parametrize("reduce", REDUCERS)
    @async_test
    async def test_seeds_from_initial_or_the_first_item(self, reduce):
        """An omitted initial takes the first item; ``None`` is a real seed."""
        seeds = []

        def add(total, item):
            seeds.append(total)
            return (total or 0) + item

        empty = reduce(add, [])

        with pytest.raises(TypeError, match="empty iterable with no initial value"):
            await empty

        assert await reduce(add, [], initial=5) == 5
        assert await reduce(add, [1, 2], initial=None) == 3
        assert seeds == [None, 1]


def _close_sync(stream: Closable, *closables: object, times: int = 1) -> None:
    wrapper = auto_close(stream, *closables)

    for _ in range(times):
        wrapper.close()


def _close_async(stream: Closable, *closables: object, times: int = 1) -> None:
    async def main() -> None:
        wrapper = aauto_close(stream, *closables)

        for _ in range(times):
            await wrapper.aclose()

    run(main)


class _CountedSource:
    """Stands in for a two-item source with no close that records each pull."""

    def __init__(self, pulls: list[int]) -> None:
        self.pulls = pulls

    def __iter__(self) -> _CountedSource:
        return self

    def __next__(self) -> int:
        if len(self.pulls) == 2:
            raise StopIteration

        self.pulls.append(len(self.pulls))
        return self.pulls[-1]

    def __aiter__(self) -> _CountedSource:
        return self

    async def __anext__(self) -> int:
        try:
            item = next(self)
        except StopIteration:
            raise StopAsyncIteration from None

        return item


def _read_after_close_sync(pulls: list[int]) -> list[int]:
    wrapper = auto_close(_CountedSource(pulls))
    wrapper.close()
    return list(wrapper)


def _read_after_close_to_sync(pulls: list[int]) -> list[int]:
    def main() -> list[int]:
        wrapper = to_sync(syncify, _CountedSource(pulls))
        wrapper.close()
        return list(wrapper)

    return run(asyncify, main)


def _read_after_close_async(pulls: list[int]) -> list[int]:
    async def main() -> list[int]:
        wrapper = aauto_close(_CountedSource(pulls))
        await wrapper.aclose()
        return await alist(wrapper)

    return run(main)


def _drain_sync(stream: Closable, *closables: object) -> list[int]:
    return list(auto_close(stream, *closables))


def _drain_async(stream: Closable, *closables: object) -> list[int]:
    return run(alist, aauto_close(stream, *closables))


def _start_sync(closes: list[str], *, finish: bool) -> None:
    wrapper = auto_close(iter([1, 2]), Closable("a", closes))
    next(wrapper)

    if finish:
        wrapper.close()


def _start_async(closes: list[str], *, finish: bool) -> None:
    async def main() -> None:
        wrapper = aauto_close(as_async([1, 2]), Closable("a", closes))
        await anext(wrapper)

        if finish:
            await wrapper.aclose()

    run(main)


def _gen_tracked(closes: list[str]) -> Iterator[int]:
    try:
        yield from (1, 2)
    finally:
        closes.append("gen")


def _drop_sync_streams(closes: list[str]) -> None:
    next(auto_close(_gen_tracked(closes), (x for x in "ab")))


def _drop_async_streams(closes: list[str]) -> None:
    async def main() -> None:
        await anext(aauto_close(_agen_tracked(closes), _gen_tracked(closes)))

    run(main)


def _open_sync() -> tuple[object, Callable[[], object]]:
    wrapper = auto_close(iter([1, 2]), Closable("a", []))
    next(wrapper)
    return wrapper, wrapper.close


def _open_async() -> tuple[object, Callable[[], object]]:
    wrapper = aauto_close(as_async([1, 2]), Closable("a", []))

    async def main() -> None:
        await anext(wrapper)

    run(main)
    return wrapper, partial(run, wrapper.aclose)


def _open_pipeline_run() -> tuple[object, Callable[[], object]]:
    definition = PipelineDefinition.from_module("hash")
    stream = _PipelineStream(definition, dispatcher, X_ROWS)
    next(stream)
    return stream, stream.close


AUTO_CLOSERS = [
    pytest.param(_close_sync, id="sync"),
    pytest.param(_close_async, id="async", marks=skipif_sync),
]


AUTO_CLOSE_STARTERS = [
    pytest.param(_start_sync, "auto_close", id="sync"),
    pytest.param(_start_async, "aauto_close", id="async", marks=skipif_sync),
]


AUTO_CLOSE_UNCLOSED = [
    pytest.param(_start_sync, "auto_close", ["a"], id="sync-closes"),
    pytest.param(_start_async, "aauto_close", [], id="async", marks=skipif_sync),
]


AUTO_CLOSE_STREAMS_ONLY = [
    pytest.param(_drop_sync_streams, ["gen"], id="sync"),
    pytest.param(_drop_async_streams, ["agen"], id="async", marks=skipif_sync),
]


AUTO_CLOSE_READS_AFTER_CLOSE = [
    pytest.param(_read_after_close_sync, id="sync"),
    pytest.param(_read_after_close_async, id="async", marks=skipif_sync),
    pytest.param(_read_after_close_to_sync, id="to_sync", marks=skipif_sync),
]


AUTO_CLOSE_DRAINS = [
    pytest.param(_drain_sync, id="sync"),
    pytest.param(_drain_async, id="async", marks=skipif_sync),
]


# A started instance, and the module globals interpreter exit has set to None.
FINALIZERS = [
    pytest.param(_open_sync, [f"{_ITERUTILS}.{name}" for name in _HELPERS], id="sync"),
    pytest.param(
        _open_async,
        [f"riko.bado._aiterutils.{name}" for name in _HELPERS],
        id="async",
        marks=skipif_sync,
    ),
    pytest.param(_open_sync, _HELPER_WARNINGS, id="sync-helpers"),
    pytest.param(_open_async, _HELPER_WARNINGS, id="async-helpers", marks=skipif_sync),
    pytest.param(_open_pipeline_run, ["riko.runtime._run.warn_unclosed"], id="run"),
    pytest.param(_open_pipeline_run, _HELPER_WARNINGS, id="run-helpers"),
]


class _ClosableHandle(Closable):
    """Stands in for a closable handle that hands out a distinct closable cursor."""

    def __iter__(self) -> Closable:
        return Closable("cursor", self.closes)

    def __aiter__(self) -> Closable:
        return Closable("cursor", self.closes)


def _handle(closes: list[str]) -> tuple[Closable, ...]:
    return (_ClosableHandle("handle", closes),)


def _handle_also_closable(closes: list[str]) -> tuple[Closable, ...]:
    handle = _ClosableHandle("handle", closes)
    return handle, handle


def _self_iterating(closes: list[str]) -> tuple[Closable, ...]:
    return (Closable("stream", closes),)


def _self_iterating_also_closable(closes: list[str]) -> tuple[Closable, ...]:
    stream = Closable("stream", closes)
    return stream, stream


# A wrapper's source and closables, and the closes one wrapper close makes.
OWNED_SOURCES = [
    pytest.param(_handle, ["cursor", "handle"], id="distinct-cursor"),
    pytest.param(_handle_also_closable, ["cursor", "handle"], id="handle-closable"),
    pytest.param(_self_iterating, ["stream"], id="self-iterating"),
    pytest.param(_self_iterating_also_closable, ["stream"], id="self-closable"),
]


def _async_only_source(closes: list[str]) -> tuple[Closable, ...]:
    return (AcloseOnlyClosable("stream", closes),)


def _async_only_closable(closes: list[str]) -> tuple[Closable, ...]:
    return Closable("stream", closes), AcloseOnlyClosable("a", closes)


# A wrapper's source and closables, one of which only closes asynchronously.
ASYNC_ONLY_OWNED = [
    pytest.param(_async_only_source, id="source"),
    pytest.param(_async_only_closable, id="closable"),
]


class _CancellingClosable(Closable):
    """Stands in for a value whose async close records itself, then is cancelled."""

    def __init__(self, name: str, closes: list[str], scope: CancelScope) -> None:
        super().__init__(name, closes)
        self.scope = scope

    async def aclose(self) -> None:
        self.closes.append(self.name)
        self.scope.cancel()
        await lowlevel.checkpoint()


class _FinallyClosable(AcloseOnlyClosable):
    """Stands in for a value whose async close awaits, then records itself anyway."""

    async def aclose(self) -> None:
        try:
            await lowlevel.checkpoint()
        finally:
            self.closes.append(self.name)


# Whether sync closes run on the event loop, and the closes a cancelled aclose makes.
CANCELLED_CLOSES = [
    pytest.param(True, ["first", "later", "sync"], id="inline"),
    pytest.param(
        False,
        ["first", "later", "sync"],
        id="worker",
        marks=pytest.mark.xfail(
            strict=True,
            raises=AssertionError,
            reason=(
                "handing a cancelled close's remaining worker closes to the execution "
                "is not yet implemented"
            ),
        ),
    ),
]


class _BlockingClosable:
    """Stands in for a value whose close blocks until *release* is set."""

    def __init__(self, release: threading.Event, closes: list[str]) -> None:
        self.release = release
        self.closes = closes

    def close(self) -> None:
        self.release.wait(3)
        self.closes.append("closed")


class TestAutoClose:
    """Test the wrappers that close a stream's backing values when iteration ends."""

    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_close_before_read_closes_everything(self, close):
        closes = []
        close(Closable("stream", closes), Closable("a", closes), Closable("b", closes))
        assert closes == ["stream", "a", "b"]

    @pytest.mark.parametrize(("build", "expected"), OWNED_SOURCES)
    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_close_closes_the_source_and_its_iterator_once(
        self, close, build, expected
    ):
        closes = []
        close(*build(closes), times=2)
        assert closes == expected

    @pytest.mark.parametrize("read", AUTO_CLOSE_READS_AFTER_CLOSE)
    def test_a_closed_wrapper_is_exhausted_without_pulling(self, read):
        pulls: list[int] = []
        assert read(pulls) == []
        assert pulls == []

    @pytest.mark.parametrize("drain", AUTO_CLOSE_DRAINS)
    def test_stream_error_closes_and_propagates(self, drain):
        closes = []
        stream = Closable("stream", closes, ValueError("boom"))

        with pytest.raises(ValueError, match="boom"):
            drain(stream, Closable("a", closes))

        assert closes == ["stream", "a"]

    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_several_failed_closes_raise_together(self, close):
        closes = []
        broken = (BrokenClosable("a", closes), BrokenClosable("b", closes))

        with pytest.raises(ExceptionGroup, match="multiple errors") as info:
            close(Closable("stream", closes), *broken)

        assert closes == ["stream", "a", "b"]
        assert len(info.value.exceptions) == 2

    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_single_failed_close_raises_after_every_close(self, close):
        closes = []
        values = (BrokenClosable("a", closes), Closable("b", closes))

        with pytest.raises(OSError, match="a close failed"):
            close(Closable("stream", closes), *values)

        assert closes == ["stream", "a", "b"]

    @pytest.mark.parametrize("drain", AUTO_CLOSE_DRAINS)
    def test_close_failure_after_a_read_error_is_noted_on_it(self, drain):
        closes = []
        stream = Closable("stream", closes, ValueError("boom"))

        with pytest.raises(ValueError, match="boom") as info:
            drain(stream, BrokenClosable("a", closes))

        failure = OSError("a close failed")
        assert info.value.__notes__ == [f"closing the stream also failed: {failure!r}"]
        assert closes == ["stream", "a"]

    @pytest.mark.parametrize("drain", AUTO_CLOSE_DRAINS)
    def test_close_failure_after_exhaustion_raises(self, drain):
        closes = []

        with pytest.raises(OSError, match="a close failed"):
            drain(Closable("stream", closes), BrokenClosable("a", closes))

        assert closes == ["stream", "a"]

    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_second_close_does_nothing(self, close):
        closes = []
        close(Closable("stream", closes), Closable("a", closes), times=2)
        assert closes == ["stream", "a"]

    @pytest.mark.parametrize("build", ASYNC_ONLY_OWNED)
    def test_a_value_it_can_only_close_asynchronously_is_refused(self, build):
        closes: list[str] = []

        with pytest.raises(InvalidPipelineError, match="only close is async"):
            auto_close(*build(closes))

        assert closes == []

    @skipif_sync
    @pytest.mark.parametrize("build", ASYNC_ONLY_OWNED)
    def test_a_bridge_closes_a_value_it_can_only_close_asynchronously(self, build):
        closes: list[str] = []
        values = build(closes)
        assert list(auto_close(*values, bridge=partial(run, as_awaitable))) == []
        assert closes == [value.name for value in values]

    def test_maybe_closing_refuses_a_value_it_can_only_close_asynchronously(self):
        closes: list[str] = []

        with pytest.raises(InvalidPipelineError, match="only close is async"):
            maybe_closing(*_async_only_source(closes))

        assert closes == []

    @pytest.mark.parametrize("close", AUTO_CLOSERS)
    def test_none_closable_is_skipped(self, close):
        closes = []
        close(Closable("stream", closes), None, Closable("a", closes))
        assert closes == ["stream", "a"]

    @pytest.mark.parametrize(("start", "name", "closed"), AUTO_CLOSE_UNCLOSED)
    def test_dropping_a_started_unclosed_wrapper_warns(self, start, name, closed):
        closes = []

        with pytest.warns(ResourceWarning, match=f"unclosed {name} stream"):
            start(closes, finish=False)

        assert closes == closed

    @pytest.mark.parametrize(("start", "paths"), FINALIZERS)
    def test_finalizing_during_interpreter_shutdown_does_not_raise(
        self, start, paths, monkeypatch
    ):
        instance, close = start()

        for path in paths:
            monkeypatch.setattr(path, None)

        instance.__del__()  # noqa: PLC2801 (calls the finalizer with globals cleared)
        monkeypatch.undo()
        close()

    def test_a_failed_close_while_finalizing_stays_silent(self):
        closes = []
        wrapper = auto_close(iter([1, 2]), BrokenClosable("a", closes))
        next(wrapper)

        with pytest.warns(ResourceWarning, match="unclosed auto_close stream"):
            wrapper.__del__()  # noqa: PLC2801 (calls the finalizer directly)

        assert closes == ["a"]

    @pytest.mark.parametrize(("start", "name"), AUTO_CLOSE_STARTERS)
    def test_dropping_a_closed_wrapper_does_not_warn(self, start, name):
        closes = []

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            start(closes, finish=True)

        assert closes == ["a"]
        assert caught == []

    @pytest.mark.parametrize(("drop", "closed"), AUTO_CLOSE_STREAMS_ONLY)
    def test_dropping_an_unclosed_wrapper_of_streams_does_not_warn(self, drop, closed):
        closes = []

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            drop(closes)

        assert closes == closed
        assert caught == []

    @pytest.mark.timeout(10)
    @skipif_sync
    def test_a_cancelled_aclose_stops_waiting_for_a_worker_close(self) -> None:
        release = threading.Event()
        closes: list[str] = []

        async def main() -> None:
            blocking = _BlockingClosable(release, closes)
            wrapper = aauto_close(as_async([1]), blocking, inline=False)
            await anext(wrapper)

            with pytest.raises(TimeoutError), fail_after(1):
                await wrapper.aclose()

        start = perf_counter()
        run(main)
        assert perf_counter() - start < 2
        release.set()
        deadline = perf_counter() + 1

        while not closes and perf_counter() < deadline:
            sleep(0.01)

        assert closes == ["closed"]

    @pytest.mark.parametrize(("inline", "expected"), CANCELLED_CLOSES)
    @async_test
    async def test_a_cancelled_aclose_still_calls_every_later_close(
        self, inline: bool, expected: list[str]
    ) -> None:
        closes: list[str] = []
        scope = CancelScope()
        first = _CancellingClosable("first", closes, scope)
        later = _CancellingClosable("later", closes, scope)
        wrapper = aauto_close(first, later, Closable("sync", closes), inline=inline)

        with scope:
            await wrapper.aclose()

        with fail_after(1):
            await wrapper.aclose()

        assert scope.cancelled_caught
        assert closes == expected

    @async_test
    async def test_a_cancelled_aclose_releases_a_close_that_awaits_first(self) -> None:
        closes: list[str] = []
        scope = CancelScope()
        first = _CancellingClosable("first", closes, scope)
        wrapper = aauto_close(first, _FinallyClosable("later", closes))

        with scope, fail_after(1):
            await wrapper.aclose()

        assert scope.cancelled_caught
        assert closes == ["first", "later"]


ACLOSE_CASES = [
    pytest.param(Connection, Connection.close, id="sync-cleanup"),
    pytest.param(Connection, None, id="sync-close"),
    pytest.param(AsyncConnection, AsyncConnection.aclose, id="async-cleanup"),
    pytest.param(AsyncConnection, None, id="async-close"),
]


class TestRequireCloser:
    """Test the closer a value or its cleanup resolves to."""

    @pytest.mark.parametrize(("client_class", "cleanup"), ACLOSE_CASES)
    @async_test
    async def test_closer_closes_the_value(self, client_class, cleanup) -> None:
        client = client_class()
        closer = require_closer(client, cleanup, is_async=True)
        assert closer is not None
        await maybe_async(closer)
        assert client.closed is True


def _budgeted_probe() -> tuple[dict[str, int], Callable[[int], Awaitable[int]]]:
    state = {"current": 0, "peak": 0}

    async def leaf(x: int) -> int:
        state["current"] += 1
        state["peak"] = max(state["peak"], state["current"])
        await async_sleep(0.01)
        state["current"] -= 1
        return x

    return state, leaf


def _sync_forever(closed: list[bool]):
    index = 0

    try:
        while True:
            yield index
            index += 1
    finally:
        closed.append(True)


MAP_STREAMS = [
    pytest.param(_hosted_unordered, id="unordered"),
    pytest.param(async_map_stream, id="ordered"),
]


INFLIGHT_BOUNDS = [
    pytest.param(_hosted_unordered, 3 + 2 + 2, id="unordered"),
    pytest.param(async_map_stream, 3 + 2, id="ordered"),
]


BUDGET_ARRANGEMENTS = [
    pytest.param(_hosted_unordered, sorted, id="unordered"),
    pytest.param(async_map_stream, list, id="ordered"),
]


EARLY_CLOSE_FIRSTS = [
    pytest.param(_hosted_unordered, {0, 2}, id="unordered"),
    pytest.param(async_map_stream, {0}, id="ordered"),
]


WORKER_FAILURES = [
    pytest.param(_hosted_unordered, 1, id="lone-worker"),
    pytest.param(async_map_stream, 2, id="two-in-a-window"),
]


async def _logged(log: list[tuple[str, int]], index: int) -> int:
    log.append(("enter", index))

    try:
        await async_sleep(10 if index else 0)
    finally:
        with CancelScope(shield=True):
            await async_sleep(0.01 if index else 0)

        log.append(("exit", index))

    return index


async def _gen_logged(log: list[tuple[str, int]], index: int) -> AsyncIterator[int]:
    yield await _logged(log, index)


CROSS_TASK_CLOSES = [
    pytest.param(
        lambda closed, log: async_map_stream(
            partial(_logged, log), _forever(closed), limit=1
        ),
        id="map",
    ),
    pytest.param(
        lambda closed, log: async_map_stream(
            partial(_logged, log), _forever(closed), limit=2
        ),
        id="map-window",
        marks=pytest.mark.xfail(
            strict=True,
            raises=TimeoutError,
            reason=(
                "a source-order stream map yields nothing until its whole window "
                "finishes"
            ),
        ),
    ),
    pytest.param(
        lambda closed, log: _hosted_unordered(
            partial(_logged, log), _forever(closed), limit=2
        ),
        id="unordered-map",
    ),
    pytest.param(
        lambda closed, log: async_merge(
            [_forever(closed), _gen_logged(log, 1)], limit=2
        ),
        id="merge",
    ),
]


STREAM_OPTION_REJECTIONS = [
    pytest.param({"limit": 0}, ValueError, "limit must be at least 1", id="limit"),
    pytest.param({"buffer": -1}, ValueError, "buffer must be at least 0", id="buffer"),
    pytest.param({"limit": True}, TypeError, _SLOTS, id="limit-bool"),
    pytest.param({"limit": 2.5}, TypeError, _SLOTS, id="limit-fractional"),
    pytest.param({"buffer": True}, TypeError, _SLOTS, id="buffer-bool"),
    pytest.param({"buffer": 1.5}, TypeError, _SLOTS, id="buffer-fractional"),
]


async def _forever(closed: list[bool]):
    index = 0

    try:
        while True:
            yield index
            index += 1
    finally:
        closed.append(True)


class _AwaitingCleanupIterator:
    """Iterates itself forever, and awaits during its close before releasing."""

    def __init__(self, released: list[bool]) -> None:
        self.index, self.released = 0, released

    def __aiter__(self) -> _AwaitingCleanupIterator:
        return self

    async def __anext__(self) -> int:
        await lowlevel.checkpoint()
        self.index += 1
        return self.index

    async def aclose(self) -> None:
        await lowlevel.checkpoint()
        self.released.append(True)


async def _gen_awaiting_cleanup(released: list[bool]):
    index = 0

    try:
        while True:
            await lowlevel.checkpoint()
            index += 1
            yield index
    finally:
        await lowlevel.checkpoint()
        released.append(True)


class _CloseCountingIterator:
    """Iterates itself over three items, and fails when closed a second time."""

    def __init__(self, error: Exception | None = None) -> None:
        self.index, self.closes, self.error = 0, 0, error

    def __aiter__(self) -> _CloseCountingIterator:
        return self

    async def __anext__(self) -> int:
        if self.index >= 3:
            raise StopAsyncIteration

        self.index += 1
        return self.index

    async def aclose(self) -> None:
        self.closes += 1

        if self.closes > 1:
            msg = "closed twice"
            raise RuntimeError(msg)

        if self.error is not None:
            raise self.error


class _DistinctOwner:
    """Opens a separate iterator, and logs its own closes and the iterator's."""

    def __init__(self, closes: list[str]) -> None:
        self.closes = closes

    def __iter__(self) -> Iterator[int]:
        return _gen_tracked(self.closes)

    def close(self) -> None:
        self.closes.append("owner")


class _AsyncDistinctOwner(_DistinctOwner):
    def __aiter__(self) -> AsyncIterator[int]:
        return _agen_tracked(self.closes)

    async def aclose(self) -> None:
        self.closes.append("owner")


DISTINCT_OWNERS = [
    pytest.param(_DistinctOwner, "gen", id="sync-owner"),
    pytest.param(_AsyncDistinctOwner, "agen", id="async-owner"),
]
OWNER_STREAMS = [
    pytest.param(partial(async_map_stream, _double, limit=1), id="ordered"),
    pytest.param(partial(_hosted_unordered, _double, limit=1), id="unordered"),
]
UNLIMITED_SOURCES = [
    pytest.param(iter, id="sync-source"),
    pytest.param(as_async, id="async-source"),
]
AWAITING_CLEANUPS = [
    pytest.param(
        _AwaitingCleanupIterator,
        lambda source: _hosted_unordered(_double, source, limit=1),
        id="map-unordered",
    ),
    pytest.param(
        _AwaitingCleanupIterator,
        lambda source: async_merge([source], limit=1),
        id="merge",
        marks=_CLEANUP_CUT_SHORT,
    ),
    pytest.param(
        _gen_awaiting_cleanup,
        lambda source: async_map_stream(_double, source, limit=1),
        id="map-ordered",
        marks=_CLEANUP_CUT_SHORT,
    ),
    pytest.param(
        _gen_awaiting_cleanup,
        lambda source: (
            Pipeline.from_module("hash")
            .with_execution(concurrency=4, ordered=False)
            .open(source)
        ),
        id="pipeline-unordered",
    ),
]


async def _missing_first(x: int) -> object:
    return MISSING if x == 0 else x


class TestAsyncMapStream:
    """
    Test the bounded-memory async map streams.

    ``async_map_stream(ordered=False)`` is concurrent, order-independent, and
    bounded-memory; the default ``async_map_stream`` keeps the same bound while
    preserving source order.
    """

    @skipif_sync
    @pytest.mark.parametrize("stream", MAP_STREAMS)
    def test_empty_source_yields_nothing(self, stream):
        assert run(_collect, stream(_double, [], limit=4)) == []

    @pytest.mark.parametrize("stream", MAP_STREAMS)
    @async_test
    async def test_a_mapped_missing_is_data(self, stream):
        mapped = stream(_missing_first, range(2), limit=1, buffer=0)
        assert await _collect(mapped) == [MISSING, 1]

    @skipif_sync
    def test_accepts_async_source(self):
        async def gen():
            for i in range(5):
                yield i

        results = run(_collect, async_map_stream(_double, gen(), limit=2))
        assert sorted(results) == [0, 2, 4, 6, 8]

    @pytest.mark.parametrize(("stream", "bound"), INFLIGHT_BOUNDS)
    @async_test
    async def test_backpressure_bounds_inflight(self, stream, bound):
        """An unbounded-ish source with a slow consumer must not run far ahead."""
        total = 200
        produced = 0

        async def gen():
            nonlocal produced
            for i in range(total):
                produced += 1
                yield i

        seen = 0

        async with stream(_double, gen(), limit=3, buffer=2) as mapped:
            async for _ in mapped:
                seen += 1
                assert produced - seen <= bound
                await lowlevel.checkpoint()

        assert produced == total == seen

    @async_test
    async def test_ordered_reads_one_window_before_the_first_result(self):
        pulled = 0

        async def gen():
            nonlocal pulled
            for i in range(30):
                pulled += 1
                yield i

        async def slow(x: int) -> int:
            await async_sleep(0.01)
            return x

        async with async_map_stream(slow, gen(), limit=3, buffer=2) as mapped:
            first = await anext(mapped)
            assert (first, pulled) == (0, 3 + 2)

    @async_test
    async def test_ordered_yields_each_result_before_a_source_error(self):
        async def gen():
            yield 0
            yield 1
            raise ValueError("boom")

        async def identity(x: int) -> int:
            await lowlevel.checkpoint()
            return x

        results: list[int] = []

        async def collect() -> None:
            async with async_map_stream(identity, gen(), limit=2) as mapped:
                async for result in mapped:
                    results.append(result)

        with pytest.raises(ValueError, match="boom"):
            await collect()

        assert results == [0, 1]

    @async_test
    async def test_unordered_raises_a_source_broken_resource_error(self):
        async def gen():
            yield 1
            raise BrokenResourceError

        with pytest.raises(BrokenResourceError):
            await _collect(_hosted_unordered(_double, gen(), limit=2))

    @skipif_sync
    def test_ordered_preserves_source_order_under_skew(self):
        """The slowest item is first, so an unordered map would reorder it."""

        async def slow_first(i: int) -> int:
            await async_sleep((5 - i) * 0.01)
            return i

        result = run(_collect, async_map_stream(slow_first, range(6), limit=3))
        assert result == list(range(6))

    @async_test
    async def test_shared_budget_caps_nested_fanout(self):
        """
        Share one concurrency budget across leaf maps.

        An outer fan-out of 4 items, each with 5 leaf operations, has 20 potential
        operations but never exceeds a budget of 3. The outer fan-out remains
        unbudgeted to avoid deadlock.
        """
        state, leaf = _budgeted_probe()
        budget = Semaphore(3)

        async def source(i: int) -> list[int]:
            return await _collect(
                async_map_stream(leaf, range(5), limit=10, budget=budget)
            )

        results = await _collect(async_map_stream(source, range(4), limit=10))
        assert len(results) == 4
        assert state["peak"] <= 3

    @pytest.mark.parametrize(("stream", "arrange"), BUDGET_ARRANGEMENTS)
    @async_test
    async def test_shared_budget_caps_concurrent_streams(self, stream, arrange):
        """Two concurrent maps sharing a budget of 3 never exceed it."""
        state, leaf = _budgeted_probe()
        budget = Semaphore(3)

        def collect() -> Awaitable[list[int]]:
            return _collect(stream(leaf, range(10), limit=4, budget=budget))

        results = await gather_results([collect(), collect()])
        assert [arrange(result) for result in results] == [list(range(10))] * 2
        assert 1 < state["peak"] <= 3

    @pytest.mark.parametrize(("stream", "firsts"), EARLY_CLOSE_FIRSTS)
    @pytest.mark.parametrize(
        "source", [_forever, _sync_forever], ids=["async-source", "sync-source"]
    )
    @async_test
    async def test_early_close_stops_workers_and_closes_source(
        self, stream, firsts, source
    ):
        closed: list[bool] = []
        items = source(closed)

        with fail_after(1):
            async with stream(_double, items, limit=2) as mapped:
                first = await anext(mapped)

        assert first in firsts
        assert closed == [True]

    @pytest.mark.parametrize("drain", [True, False], ids=["drained", "early-exit"])
    @pytest.mark.parametrize("build", OWNER_STREAMS)
    @async_test
    async def test_closes_a_self_iterating_source_once(self, build, drain):
        source = _CloseCountingIterator()

        with fail_after(1):
            async with build(source) as stream:
                results = [r async for r in stream] if drain else [await anext(stream)]

        assert results == ([2, 4, 6] if drain else [2])
        assert source.closes == 1

    @pytest.mark.parametrize("drain", [True, False], ids=["drained", "early-exit"])
    @pytest.mark.parametrize(("owner", "iterator"), DISTINCT_OWNERS)
    @pytest.mark.parametrize("build", OWNER_STREAMS)
    @async_test
    async def test_closes_a_distinct_owner_and_its_iterator_once(
        self, build, owner, iterator, drain
    ):
        closes: list[str] = []

        with fail_after(1):
            async with build(owner(closes)) as stream:
                results = [r async for r in stream] if drain else [await anext(stream)]

        assert results == ([2, 4] if drain else [2])
        assert sorted(closes) == sorted([iterator, "owner"])

    @async_test
    async def test_a_failed_close_of_the_source_is_not_retried(self):
        source = _CloseCountingIterator(error=ValueError("close failed"))

        with fail_after(1), pytest.raises(ValueError, match="close failed"):
            async with async_map_stream(_double, source, limit=1) as stream:
                await anext(stream)

        assert source.closes == 1

    @skipif_sync
    @pytest.mark.parametrize(
        ("build", "expected"),
        [(_MAP, [0, 2, 4]), (_ORDERED, [0, 2, 4]), (_MERGE, [])],
        ids=["map", "ordered", "merge"],
    )
    @pytest.mark.parametrize("bound", ["limit", "buffer"])
    def test_infinite_bound_lifts_the_cap(self, build, expected, bound):
        assert sorted(run(_collect, build(**{bound: inf}))) == expected

    @pytest.mark.parametrize("adapt", UNLIMITED_SOURCES)
    @async_test
    async def test_an_unlimited_map_calls_before_reading_the_whole_source(self, adapt):
        pulls, firsts = 0, []

        def gen() -> Iterator[int]:
            nonlocal pulls

            for item in range(2000):
                pulls += 1
                yield item

        async def record(item: int) -> int:
            firsts.append(pulls)
            return item

        results = await _collect(_hosted_unordered(record, adapt(gen()), limit=inf))
        assert len(results) == 2000
        assert firsts[0] < 2000

    @pytest.mark.parametrize("build", CROSS_TASK_CLOSES)
    @async_test
    async def test_aclose_from_another_task_stops_the_stream(self, build):
        """The close leaves the caller's scopes intact and outlives no worker."""
        closed: list[bool] = []
        log: list[tuple[str, int]] = []
        reached = False

        with fail_after(1):
            async with build(closed, log) as stream:
                await anext(stream)
                await async_sleep(0.01)
                closer = require_closer(stream, is_async=True)
                assert closer is not None
                await gather_results([maybe_async(closer)])
                entered = {index for tag, index in log if tag == "enter"}
                assert 1 in entered
                assert entered == {index for tag, index in log if tag == "exit"}
                assert closed == [True]
                assert await anext(stream, None) is None
                reached = True

        assert reached

    @pytest.mark.parametrize(("stream", "limit"), WORKER_FAILURES)
    @async_test
    async def test_a_worker_failure_raises_its_own_error(self, stream, limit):
        async def fail(item: int) -> int:
            await lowlevel.checkpoint()
            raise ValueError(f"bad item {item}")

        with pytest.raises(ValueError, match="bad item 0"), fail_after(1):
            await _collect(stream(fail, range(3), limit=limit))

    @skipif_sync
    @pytest.mark.parametrize(
        "build", [_MAP, _ORDERED, _MERGE], ids=["map", "ordered", "merge"]
    )
    @pytest.mark.parametrize(("kwargs", "error", "match"), STREAM_OPTION_REJECTIONS)
    def test_rejects_bad_limit_or_buffer(self, build, kwargs, error, match):
        with pytest.raises(error, match=match):
            run(_collect, build(**kwargs))

    @pytest.mark.parametrize(("source", "build"), AWAITING_CLEANUPS)
    @async_test
    async def test_early_exit_lets_the_source_finish_its_cleanup(self, source, build):
        released: list[bool] = []

        with fail_after(1):
            async with build(source(released)) as stream:
                await anext(stream)

        assert released

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="sliding-window async ordered mapping is not yet implemented",
    )
    @async_test
    async def test_ordered_yields_ready_results_while_a_later_item_runs(self):
        """A slow second item never holds back the first result or the third start."""
        log: list[str] = []

        async def slow_second(i: int) -> int:
            log.append(f"start {i}")
            await async_sleep(0.05 if i == 1 else 0)
            log.append(f"done {i}")
            return i

        async with async_map_stream(slow_second, range(4), limit=2) as stream:
            async for i in stream:
                log.append(f"yield {i}")

        assert log.index("yield 0") < log.index("done 1")
        assert log.index("start 2") < log.index("done 1")


async def _batch(item: int) -> list[object]:
    await lowlevel.checkpoint()

    if item < 0:
        raise ValueError("call failed")

    return [MISSING if item == 0 else item]


async def _read_failure(stream: AsyncIterator[object]) -> None:
    with pytest.raises(ValueError, match="call failed"):
        await alist(stream)


def _gen_rows(closed: list[bool]) -> Iterator[int]:
    try:
        yield from range(2)
    finally:
        closed.append(True)


async def _fail_mid_batch(
    batch: Iterable[int], start_soon: StartSoon
) -> _HostedFlatMap[int, int]:
    """Reads the first row of ``batch``, then waits until a sibling call fails."""
    gate = Event()

    async def call(item: int) -> Iterable[int]:
        if item:
            await gate.wait()
            raise ValueError("call failed")

        return batch

    args = (call, range(2))
    stream = async_flat_map_unordered(*args, start_soon=start_soon, limit=2)

    assert isinstance(stream, _HostedFlatMap)
    assert await anext(stream) == 0
    gate.set()
    await stream._task.done.wait()
    return stream


ENDED_FLAT_MAPS = [
    pytest.param([1], methodcaller("aclose"), id="closed-unread"),
    pytest.param([1], alist, id="drained"),
    pytest.param([-1], _read_failure, id="failed"),
]


class TestAsyncFlatMap:
    """Test ``async_flat_map`` in source order and in completion order."""

    @async_test
    async def test_a_missing_in_a_batch_is_data(self):
        async with create_task_group() as tg:
            stream = async_flat_map_unordered(_batch, [0], start_soon=tg.start_soon)

            assert await alist(stream) == [MISSING]
            await stream.aclose()

    @pytest.mark.parametrize(("source", "end"), ENDED_FLAT_MAPS)
    @async_test
    async def test_an_ended_stream_stays_ended(self, source, end):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async with create_task_group() as tg:
                start_soon = tg.start_soon
                stream = async_flat_map_unordered(_batch, source, start_soon=start_soon)

                with fail_after(1):
                    await end(stream)

                    with pytest.raises(StopAsyncIteration):
                        await anext(stream)

                    await stream.aclose()

                del stream
                gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_an_unread_stream_dropped_unclosed_warns_nothing(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async with create_task_group() as tg:
                stream = async_flat_map_unordered(_batch, [1], start_soon=tg.start_soon)

                del stream
                gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_a_sibling_failure_closes_the_batch_being_read(self):
        closed: list[bool] = []

        async with create_task_group() as tg:
            with fail_after(1):
                stream = await _fail_mid_batch(_gen_rows(closed), tg.start_soon)

            assert closed == [True]
            await stream.aclose()

    @async_test
    async def test_closing_an_unread_stream_closes_its_source(self):
        closes: list[str] = []

        async with create_task_group() as tg:
            source = Closable("source", closes)
            stream = async_flat_map_unordered(_batch, source, start_soon=tg.start_soon)

            with fail_after(1):
                await stream.aclose()

        assert closes == ["source"]

    @async_test
    async def test_a_recorded_failure_raises_before_the_rest_of_the_batch(self):
        async with create_task_group() as tg:
            with fail_after(1):
                stream = await _fail_mid_batch([0, 1], tg.start_soon)

            with pytest.raises(ValueError, match="call failed"):
                await anext(stream)

            await stream.aclose()

    @pytest.mark.xfail(
        strict=True,
        raises=CancelledError,
        reason=(
            "raising when a source cancels itself on the in-task batch path is not yet "
            "implemented"
        ),
    )
    @async_test
    async def test_an_ordered_flat_map_source_cancelled_from_within_raises(self):
        received, results = Event(), []

        async def batch(item: int) -> list[int]:
            return [item]

        async def collect() -> None:
            source = _gen_then_cancelled(received)
            stream = async_flat_map(batch, source, limit=1)

            async for result in stream:
                results.append(result)
                received.set()

        with fail_after(1), pytest.raises(CancelledCallError):
            await collect()

        assert results == [1]


class _FanInSource:
    """A source that yields one item, then ends or waits forever, and records use."""

    def __init__(
        self,
        *,
        ends: bool = False,
        error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.ends, self.error, self.close_error = ends, error, close_error
        self.started = self.closed = self._sent = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> int:
        self.started = True

        if self.error is not None:
            raise self.error

        if self._sent and self.ends:
            raise StopAsyncIteration

        if self._sent:
            await Event().wait()

        self._sent = True
        return 0

    async def aclose(self) -> None:
        self.closed = True

        if self.close_error is not None:
            raise self.close_error


class _GatedSource:
    """Yields ``items``, holding each read after the first until ``gate`` is set."""

    def __init__(self, items: list[int]) -> None:
        self.items, self.log = iter(items), list[str]()
        self.reached, self.gate = Event(), Event()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> int:
        if self.log:
            self.reached.set()

            try:
                await self.gate.wait()
            except get_cancelled_exc_class():
                self.log.append("cancelled")
                raise

        self.log.append("read")

        if (item := next(self.items, None)) is None:
            raise StopAsyncIteration

        return item

    async def aclose(self) -> None:
        self.log.append("close")


async def _no_read(_: list[FanInBranch[int]]) -> None:
    pass


async def _drain_then_close(branch: FanInBranch[int]) -> None:
    assert await alist(branch) == [0]
    await branch.aclose()


# Each first read: the fan-in's limit, whether its sources end, the read, and the
# branches it leaves open.
FAN_IN_READS = [
    pytest.param(2, False, _no_read, set(), id="closed-before-any-read"),
    pytest.param(2, False, lambda b: anext(b[0]), {0, 1}, id="up-to-the-limit"),
    pytest.param(1, False, lambda b: anext(b[2]), {0, 2}, id="out-of-order"),
    pytest.param(1, True, lambda b: alist(b[0]), {0, 1}, id="finished-admits"),
]
# Each end of an open, speculatively read branch: its source and what the end raises.
FAN_IN_FAILURES = [
    pytest.param(
        {"error": ValueError("read failed")},
        anext,
        pytest.raises(ValueError, match="read failed"),
        id="read-failure-on-read",
    ),
    pytest.param(
        {"error": ValueError("read failed")},
        methodcaller("aclose"),
        nullcontext(),
        id="read-failure-on-close",
    ),
    pytest.param(
        {"close_error": OSError("close failed")},
        methodcaller("aclose"),
        pytest.raises(OSError, match="close failed"),
        id="close-failure-on-close",
    ),
    pytest.param(
        {"ends": True, "close_error": OSError("close failed")},
        _drain_then_close,
        pytest.raises(OSError, match="close failed"),
        id="close-failure-after-the-last-read",
    ),
]


class TestFanIn:
    """Test ``build_fan_in`` branches reading their sources ahead."""

    @pytest.mark.parametrize(("limit", "ends", "read", "opened"), FAN_IN_READS)
    @async_test
    async def test_a_first_read_opens_branches_in_port_order(
        self, limit, ends, read, opened
    ):
        sources = [_FanInSource(ends=ends) for _ in range(3)]

        async with create_task_group() as tg:
            branches = build_fan_in(*sources, start_soon=tg.start_soon, limit=limit)

            with fail_after(1):
                await read(branches)
                await aclose_each(*branches)
                assert [await alist(branch) for branch in branches] == [[], [], []]

        assert {port for port, source in enumerate(sources) if source.started} == opened
        assert all(source.closed for source in sources)

    @pytest.mark.parametrize(("kwargs", "end", "raises"), FAN_IN_FAILURES)
    @async_test
    async def test_a_held_failure_raises_only_where_it_belongs(
        self, kwargs, end, raises
    ):
        sources = [_FanInSource(), _FanInSource(**kwargs)]

        async with create_task_group() as tg:
            first, second = build_fan_in(*sources, start_soon=tg.start_soon, limit=2)

            with fail_after(1):
                assert await anext(first) == 0

                if "error" in kwargs:
                    await second._task.done.wait()

                with raises:
                    await end(second)

                await first.aclose()

    @async_test
    async def test_a_cancelled_host_fails_the_next_read_and_opens_no_other_branch(self):
        sources, host = [_FanInSource(), _FanInSource()], create_task_group()
        first, _ = build_fan_in(*sources, start_soon=host.start_soon, limit=1)

        with fail_after(1):
            async with host:
                assert await anext(first) == 0
                host.cancel_scope.cancel()

            with pytest.raises(CancelledCallError):
                await anext(first)

        assert (sources[0].closed, sources[1].started) == (True, False)

    @async_test
    async def test_closing_an_opened_branch_lets_its_source_finish_its_cleanup(self):
        released: list[bool] = []

        with fail_after(1):
            async with create_task_group() as tg:
                source = _AwaitingCleanupIterator(released)
                (branch,) = build_fan_in(source, start_soon=tg.start_soon, limit=1)
                await anext(branch)
                await branch.aclose()

        assert released == [True]

    @async_test
    async def test_two_tasks_closing_an_unread_branch_close_its_source_once(self):
        log: list[str] = []

        class _LoggedClose(_AwaitingCleanupIterator):
            async def aclose(self) -> None:
                log.append("enter")
                await async_sleep(0.01)
                log.append("exit")

        with fail_after(1):
            async with create_task_group() as tg:
                (branch,) = build_fan_in(_LoggedClose([]), start_soon=tg.start_soon)

                async with create_task_group() as closers:
                    closers.start_soon(branch.aclose)
                    closers.start_soon(branch.aclose)

        assert log == ["enter", "exit"]

    @async_test
    async def test_closing_an_unopened_branch_again_finishes_a_cancelled_close(self):
        released: list[bool] = []

        with fail_after(1):
            async with create_task_group() as tg:
                sources = [_FanInSource(), _AwaitingCleanupIterator(released)]
                first, second = build_fan_in(
                    *sources, start_soon=tg.start_soon, limit=1
                )

                with CancelScope() as scope:
                    scope.cancel()
                    await second.aclose()

                await second.aclose()
                await first.aclose()

        assert released == [True]

    @async_test
    async def test_an_unread_fan_in_dropped_unclosed_warns_nothing(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async with create_task_group() as tg:
                start_soon = tg.start_soon
                branches = build_fan_in(_FanInSource(), start_soon=start_soon, limit=1)

                del branches
                gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_a_failing_host_leaves_nothing_open(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            source = _FanInSource()
            (branch,) = build_fan_in(source, start_soon=refuse_start, limit=1)

            with pytest.raises(RuntimeError, match="the host has ended"):
                await anext(branch)

            del branch
            gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_closing_a_branch_mid_read_leaves_a_sibling_split_branch_whole(self):
        source = _GatedSource([0, 1, 2])

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(source, start_soon=tg.start_soon)
                first, sibling = tee.branch(), tee.branch()
                (branch,) = build_fan_in(first, start_soon=tg.start_soon, limit=1)
                assert await anext(branch) == 0
                await source.reached.wait()
                assert source.log == ["read"]
                await branch.aclose()
                assert source.log.count("read") == 1
                source.gate.set()
                assert await alist(sibling) == [0, 1, 2]


class TestAsyncMerge:
    @async_test
    async def test_early_close_closes_every_source(self):
        """Closing the merge after one item closes every source cleanly."""
        closed: list[bool] = []

        with fail_after(1):
            async with async_merge(
                [_forever(closed), _forever(closed)], limit=2
            ) as merged:
                await anext(merged)

        assert closed == [True, True]

    @async_test
    async def test_a_lone_worker_failure_raises_its_own_error(self):
        async def fail() -> AsyncGenerator[int]:
            yield 1
            await lowlevel.checkpoint()
            raise ValueError("bad source")

        with pytest.raises(ValueError, match="bad source"), fail_after(1):
            await _collect(async_merge([fail(), gen_items([2])], limit=1))

    @skipif_sync
    def test_async_merge_yields_every_value(self):
        """More iterables than ``limit`` still merge in full."""
        iterables = [gen_items([1, 2]), gen_items([3, 4]), gen_items([5])]
        assert sorted(run(_collect, async_merge(iterables, limit=2))) == [1, 2, 3, 4, 5]

    @async_test
    async def test_async_merge_interleaves_across_iterables(self):
        """A fast iterable's items surface before a slow one finishes (incremental)."""
        slow = gen_items(["slow1", "slow2"], delay=0.05)
        fast = gen_items(["fast1", "fast2"])
        out = await _collect(async_merge([slow, fast], limit=2))
        assert sorted(out) == ["fast1", "fast2", "slow1", "slow2"]
        assert out.index("fast2") < out.index("slow2")


class TestGatherResults:
    @async_test
    async def test_gather_results_preserves_none_positions(self):
        """A legitimate ``None`` result stays in place; output aligns with inputs."""
        awaitables = [async_return(None), async_return(1), async_return(None)]
        result = await gather_results(awaitables)
        assert result == [None, 1, None]


def _echo(value: int, **options: object) -> tuple[int, dict[str, object], int]:
    return value, options, threading.get_ident()


async def _aecho(value: int, **options: object) -> tuple[int, dict[str, object], int]:
    return _echo(value, **options)


def _echo_later(value: int, **options: object) -> Awaitable[tuple]:
    return _aecho(value, **options)


class _AsyncEcho:
    async def __call__(
        self, value: int, **options: object
    ) -> tuple[int, dict[str, object], int]:
        return _echo(value, **options)


RUNNER_CALLABLES = [
    pytest.param(_echo, id="sync"),
    pytest.param(_aecho, id="async"),
    pytest.param(_echo_later, id="sync-returns-awaitable"),
]


RUNNERS = [
    pytest.param(maybe_async, id="inline"),
    pytest.param(asyncify, id="worker"),
    pytest.param(asyncify.using(abandon_on_cancel=True), id="abandoning-worker"),
]


ASYNC_CALLABLES = [
    pytest.param(maybe_async, id="inline-runner"),
    pytest.param(asyncify, id="worker-runner"),
    pytest.param(partial(_AsyncEcho()), id="partial-of-async-instance"),
    pytest.param(partial(partial(_aecho)), id="nested-partial"),
    pytest.param(partial(partial(_AsyncEcho())), id="nested-partial-of-async-instance"),
]


RUNNER_PARTIALS = [
    pytest.param(async_partial, id="async_partial"),
    pytest.param(asyncify.partial, id="worker-partial"),
]


class TestAsyncRunner:
    """Test the runner that awaits a sync or async callable's result."""

    @pytest.mark.parametrize("runner", RUNNERS)
    @pytest.mark.parametrize("func", RUNNER_CALLABLES)
    @async_test
    async def test_runner_forwards_every_argument_to_the_callee(
        self, func, runner
    ) -> None:
        options = {"inline": 0, "limiter": 1, "abandon_on_cancel": 2, "mode": "fast"}
        value, received, _ = await runner(func, 1, **options)
        assert (value, received) == (1, options)

    @async_test
    async def test_a_worker_runner_using_inline_runs_on_the_loop(self) -> None:
        _, _, ident = await asyncify.using(inline=True)(_echo, 1)
        assert ident == threading.get_ident()

    @async_test
    async def test_using_keeps_the_settings_it_does_not_change(self) -> None:
        limiter = CapacityLimiter(1)
        limited = asyncify.using(abandon_on_cancel=True).using(limiter=limiter)
        cleared = limited.using(limiter=None)
        expected = [(False, limiter, True), (False, None, True), (False, None, False)]
        runners = [limited, cleared, asyncify]
        settings = [(r.inline, r.limiter, r.abandon_on_cancel) for r in runners]
        assert settings == expected
        assert await limited(_echo, 1, limiter=2) == (1, {"limiter": 2}, ANY)

    @pytest.mark.parametrize("build", RUNNER_PARTIALS)
    @async_test
    async def test_partial_binds_arguments_for_repeated_calls(self, build) -> None:
        call = build(_echo, mode="fast")
        assert is_async_callable(call)
        assert iscoroutinefunction(call)
        results = [(await call(value))[:2] for value in (1, 2)]
        assert results == [(1, {"mode": "fast"}), (2, {"mode": "fast"})]

    @async_test
    async def test_partial_awaits_an_async_instance_without_a_worker(self) -> None:
        call: AsyncFunc[tuple[int, dict[str, object], int]] = asyncify.partial(
            _AsyncEcho(), mode="fast"
        )

        with patch("riko.bado._util._asyncify", wraps=backend_asyncify) as worker:
            value, received, _ = await call(1)

        assert (value, received, worker.call_count) == (1, {"mode": "fast"}, 0)

    @pytest.mark.parametrize("func", ASYNC_CALLABLES)
    def test_is_async_callable_sees_through_runners_and_partials(self, func) -> None:
        assert is_async_callable(func)
