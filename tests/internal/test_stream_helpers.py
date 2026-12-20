# vim: sw=4:ts=4:expandtab
"""Provides internal tests for mapping, merging, and closing streams."""

from __future__ import annotations

import gc
import threading
import warnings
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from functools import partial
from math import inf
from operator import methodcaller
from time import perf_counter, sleep
from typing import TYPE_CHECKING

import pytest

from riko.bado import as_async, async_chain, run
from riko.bado._aiterutils import maybe_aclosing
from riko.bado._async_tee import AsyncTee
from riko.bado._backend import (
    BrokenResourceError,
    CancelScope,
    Event,
    Semaphore,
    async_sleep,
    create_task_group,
    fail_after,
    gather,
    get_cancelled_exc_class,
    lowlevel,
    move_on_after,
)
from riko.bado._concurrent import (
    HostedStream,
    _build_reads,
    async_flat_map,
    async_flat_map_unordered,
    async_map_stream,
)
from riko.bado._map import async_map
from riko.bado._util import (
    UnwindScope,
    as_awaitable,
    asyncify,
    maybe_async,
    open_task_group,
    syncify,
)
from riko.bado.itertools import (
    aauto_close,
    aislice,
    alist,
    amap,
    async_iter,
    coop_reduce,
)
from riko.base._exceptions import CancelledCallError, InvalidPipelineError
from riko.base._iterutils import auto_close, log_failures, maybe_closing
from riko.definitions._pipeline_definition import PipelineDefinition
from riko.execution._adapt import to_sync
from riko.runtime._pipeline import Pipeline
from riko.runtime._resolver import dispatcher
from riko.runtime._run import _PipelineStream
from riko.types._io import require_closer
from tests import X_ROWS, async_test, skipif_sync, strict_xfail
from tests._resources import AsyncConnection, Connection
from tests._streams import (
    AcloseOnlyClosable,
    AsyncPullLog,
    AwaitingCleanupIterator,
    BrokenClosable,
    Closable,
    gen_items,
    refuse_start,
)

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterable,
        AsyncIterator,
        Awaitable,
        Callable,
        Iterable,
        Iterator,
    )
    from contextlib import AbstractAsyncContextManager

    from riko.bado._concurrent import StartSoon
    from riko.types._streams import AnyIterable, ClosableAsyncStream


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
_HELPERS = ("has_open_resource", "warn_unclosed")
_ITERUTILS = "riko.base._iterutils"
_HELD: ContextVar[str | None] = ContextVar("held", default=None)
_HELPER_WARNINGS = ("riko.base._iterutils.warnings",)
_REFUSAL = "RuntimeError('the host has ended')"
_SLOTS = "must be an integer"
_CLEANUP_CUT_SHORT = pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "leaving a stopped source's awaiting cleanup uncancelled is not yet implemented"
    ),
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


async def _failed_call(item: int) -> int:
    raise ValueError(item)


async def _gen_then_cancelled(received: Event) -> AsyncIterator[int]:
    """Yields one item, then is cancelled from within once the reader has it."""
    yield 1
    await received.wait()
    raise get_cancelled_exc_class()


async def _gen_doubled(x: int) -> AsyncIterator[int]:
    yield x * 2


@asynccontextmanager
async def _open_flat(
    build, source: AnyIterable[int], *, func=_gen_doubled, limit: int = 1
) -> AsyncGenerator[AsyncIterator[int]]:
    async with open_task_group() as tg:
        stream = build(func, source, start_soon=tg.start_soon, limit=limit)

        async with maybe_aclosing(stream):
            yield stream


def _open_flat_item(source: AnyIterable[int]):
    """Opens an unordered flat map whose one item stream is ``source``."""
    return _open_flat(async_flat_map_unordered, [0], func=lambda _: source)


# Each mapper over a call whose own awaited operation is cancelled: eager, ordered, and
# completion order.
CANCELLED_CALLS = [
    pytest.param(lambda func: async_map(func, [1]), id="eager"),
    pytest.param(lambda func: _collect(async_map_stream(func, [1])), id="ordered"),
    pytest.param(lambda func: _collect(_hosted_unordered(func, [1])), id="unordered"),
]
# Each mapper over failing calls: one call, and two calls in an ordered window and in
# completion order.
FAILED_CALLS = [
    pytest.param(lambda func: async_map(func, [1]), id="lone"),
    pytest.param(
        lambda func: _collect(async_map_stream(func, [1, 2], limit=2)), id="ordered"
    ),
    pytest.param(
        lambda func: _collect(_hosted_unordered(func, [1, 2], limit=2)), id="unordered"
    ),
]
# Each stream over a source whose own awaited operation is cancelled.
CANCELLED_SOURCES = [
    pytest.param(partial(_hosted_unordered, _double, limit=1), id="map"),
    pytest.param(partial(_hosted_unordered, _double, limit=inf), id="map-unlimited"),
    pytest.param(partial(async_map_stream, _double, limit=1), id="ordered"),
    pytest.param(_open_flat_item, id="flat-unordered-item"),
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

    @pytest.mark.parametrize("gather", FAILED_CALLS)
    @async_test
    async def test_a_failed_call_is_raised_without_its_task_group_as_context(
        self, gather
    ):
        with fail_after(1), pytest.raises(ValueError, match=r"^[12]") as caught:
            await gather(_failed_call)

        assert caught.value.__context__ is None


class TestCoopReduce:
    @async_test
    async def test_seeds_from_initial_or_the_first_item(self):
        """An omitted initial takes the first item; ``None`` is a real seed."""
        seeds = []

        def add(total, item):
            seeds.append(total)
            return (total or 0) + item

        empty = coop_reduce(add, [])

        with pytest.raises(TypeError, match="empty iterable with no initial value"):
            await empty

        assert await coop_reduce(add, [], initial=5) == 5
        assert await coop_reduce(add, [1, 2], initial=None) == 3
        assert seeds == [None, 1]


def _reduce_slowly(step: Callable[[], object]) -> Awaitable[object]:
    return coop_reduce(lambda total, _: step(), range(10), initial=0)


def _drain_slowly(step: Callable[[], object]) -> Awaitable[object]:
    return alist(as_async((step() for _ in range(10)), cooperative=True))


COOPERATIVE_RUNS = [
    pytest.param(_reduce_slowly, id="coop-reduce"),
    pytest.param(_drain_slowly, id="cooperative-as-async"),
]


class TestCooperativeYields:
    @pytest.mark.parametrize("run_slowly", COOPERATIVE_RUNS)
    @async_test
    async def test_a_long_run_of_blocking_steps_lets_other_tasks_run(self, run_slowly):
        """
        A run of blocking sync steps yields mid-run, so a deadline can land.

        A task started beside it records whether it ran before the last step; a run
        that never yields finishes every step first.
        """
        ran = Event()
        saw_loop = []

        async def tick():
            ran.set()

        def step():
            saw_loop.append(ran.is_set())
            sleep(0.002)

        with fail_after(5):
            async with create_task_group() as tg:
                tg.start_soon(tick)
                await run_slowly(step)

        assert any(saw_loop)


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


# Whether sync closers run on the event loop, the start_soon (built from the host's own)
# that starts the closers a cancelled scope can't run, what a cancelled aclose closes,
# and the logged refusals.
CLOSED_AFTER_CANCEL = [
    pytest.param(True, lambda _: None, ["first", "later", "sync"], [], id="inline"),
    pytest.param(
        False,
        lambda start_soon: start_soon,
        ["first", "later", "sync"],
        [],
        id="started",
    ),
    pytest.param(False, lambda _: None, ["first", "later"], [], id="worker"),
    pytest.param(
        False, lambda _: refuse_start, ["first", "later"], [_REFUSAL], id="refused"
    ),
]
# A refused start's closer, and what its in-place close raises along with the refusal.
REFUSED_CLOSES = [
    pytest.param(Closable, [], id="closes"),
    pytest.param(BrokenClosable, [RuntimeError, OSError], id="fails"),
]


class _BlockingClosable:
    """Stands in for a value whose close blocks until *release* is set."""

    def __init__(self, release: threading.Event, closes: list[str]) -> None:
        self.release = release
        self.closes = closes

    def close(self) -> None:
        self.release.wait(3)
        self.closes.append("closed")


class TestLogFailures:
    def test_each_failure_is_logged_with_only_its_own_note(self, caplog):
        primary = OSError("read failed")
        failures = [OSError(f"close {index} failed") for index in range(3)]

        with caplog.at_level("WARNING", logger="riko"):
            log_failures("closing", *failures, primary=primary)

        notes = [f"closing also failed: {failure!r}" for failure in failures]
        assert [record.getMessage() for record in caplog.records] == notes
        assert primary.__notes__ == notes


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

    @async_test
    async def test_close_failure_after_a_cancelled_read_raises_over_it(self):
        """A cancellation's scope discards notes, so the close failure is raised."""
        closes: list[str] = []
        received = Event()
        received.set()
        stream = aauto_close(_gen_then_cancelled(received), BrokenClosable("a", closes))
        assert await anext(stream) == 1

        with pytest.raises(OSError, match="a close failed") as info:
            await anext(stream)

        assert isinstance(info.value.__context__, get_cancelled_exc_class())
        assert not hasattr(info.value.__context__, "__notes__")
        assert closes == ["a"]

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

        with pytest.raises(InvalidPipelineError, match="only be closed asynchronously"):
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

        with pytest.raises(InvalidPipelineError, match="only be closed asynchronously"):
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

    @pytest.mark.parametrize("starts", [False, True], ids=["skips", "starts"])
    @pytest.mark.timeout(10)
    @skipif_sync
    def test_a_cancelled_aclose_stops_waiting_for_a_worker_close(
        self, starts: bool
    ) -> None:
        release = threading.Event()
        closes: list[str] = []
        started: list[object] = []

        async def main() -> None:
            blocking = _BlockingClosable(release, closes)
            start_soon = started.append if starts else None
            stream = as_async([1])
            wrapper = aauto_close(stream, blocking, inline=False, start_soon=start_soon)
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

        assert (closes, started) == (["closed"], [])

    @pytest.mark.parametrize(
        ("inline", "build_start_soon", "expected", "refusals"), CLOSED_AFTER_CANCEL
    )
    @async_test
    async def test_a_cancelled_aclose_still_calls_every_later_close(
        self,
        riko_warnings,
        inline: bool,
        build_start_soon: Callable[[StartSoon], StartSoon | None],
        expected: list[str],
        refusals: list[str],
    ) -> None:
        closes: list[str] = []
        scope = CancelScope()
        first = _CancellingClosable("first", closes, scope)
        later = _CancellingClosable("later", closes, scope)
        sync = Closable("sync", closes)

        with fail_after(1):
            async with create_task_group() as tg:
                start_soon = build_start_soon(tg.start_soon)
                closables = (first, later, sync)
                wrapper = aauto_close(*closables, inline=inline, start_soon=start_soon)

                with scope:
                    await wrapper.aclose()

                await wrapper.aclose()

        assert scope.cancelled_caught
        assert closes == expected
        warned = [repr(record.exc_info[1]) for record in riko_warnings.records]
        assert warned == refusals

    @pytest.mark.parametrize(("make", "raised"), REFUSED_CLOSES)
    @async_test
    async def test_a_refused_close_start_closes_in_place(
        self, riko_warnings, make, raised
    ) -> None:
        closes, failures = list[str](), list[Exception]()
        wrapper = aauto_close(
            make("sync", closes), inline=False, start_soon=refuse_start
        )

        with fail_after(1), CancelScope() as scope:
            scope.cancel()
            try:
                await lowlevel.checkpoint()
            finally:
                with CancelScope(shield=True):
                    try:
                        await wrapper.aclose()
                    except ExceptionGroup as group:
                        failures.extend(group.exceptions)

        assert (closes, [type(failure) for failure in failures]) == (["sync"], raised)
        assert riko_warnings.records == []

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
        lambda closed, log: _open_flat(
            async_flat_map_unordered,
            [0, 1],
            func=lambda index: _forever(closed) if index == 0 else _gen_logged(log, 1),
            limit=2,
        ),
        id="flat-unordered-items",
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


async def _gen_holding(hold: str, closed: list[str]) -> AsyncIterator[int]:
    token = _HELD.set(hold) if hold == "context" else None

    try:
        with CancelScope() if hold == "cancel-scope" else nullcontext():
            for x in range(3):
                yield x
                await async_sleep(0.01)
    finally:
        if token is not None:
            _HELD.reset(token)

        closed.append(hold)


def _flat_ordered[T, S](
    func: Callable[[T], AsyncIterable[S]],
    source: AnyIterable[T],
    *,
    start_soon,
    **kwargs,
) -> ClosableAsyncStream[S]:
    return async_flat_map(func, source, start_soon=start_soon, **kwargs)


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
        AwaitingCleanupIterator,
        lambda source: _hosted_unordered(_double, source, limit=1),
        id="map-unordered",
    ),
    pytest.param(AwaitingCleanupIterator, _open_flat_item, id="flat-unordered-item"),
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
    pytest.param(
        _gen_awaiting_cleanup, partial(_open_flat, _flat_ordered), id="flat-ordered"
    ),
    pytest.param(
        AwaitingCleanupIterator,
        partial(_open_flat, async_flat_map_unordered),
        id="flat-unordered",
    ),
]

# Each stream over a source whose close fails.
FAILING_CLOSE_STREAMS = [
    pytest.param(partial(async_map_stream, _double, limit=1), id="map"),
    pytest.param(_open_flat_item, id="flat-unordered-item"),
]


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

        async def collect() -> list[int]:
            return await _collect(stream(leaf, range(10), limit=4, budget=budget))

        results = await gather(collect(), collect())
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

    @pytest.mark.parametrize("build", FAILING_CLOSE_STREAMS)
    @async_test
    async def test_a_failed_close_of_the_source_is_not_retried(self, build):
        source = _CloseCountingIterator(error=ValueError("close failed"))

        with fail_after(1), pytest.raises(ValueError, match="close failed"):
            async with build(source) as stream:
                await anext(stream)

        assert source.closes == 1

    @skipif_sync
    @pytest.mark.parametrize(
        ("build", "expected"),
        [(_MAP, [0, 2, 4]), (_ORDERED, [0, 2, 4])],
        ids=["map", "ordered"],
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
                await gather(maybe_async(closer))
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
            await async_sleep(0.01)
            raise ValueError(f"bad item {item}")

        with pytest.raises(ValueError, match="bad item 0"), fail_after(1):
            await _collect(stream(fail, range(3), limit=limit))

    @pytest.mark.parametrize("ordered", [True, False], ids=["ordered", "unordered"])
    @async_test
    async def test_an_item_error_from_a_scoped_source_raises_alone(self, ordered):
        async def fail(item: int) -> int:
            await lowlevel.checkpoint()

            if item == 3:
                raise KeyError(item)

            return item

        stream = async_map_stream(fail, _gen_scoped(5), ordered=ordered, limit=2)

        with pytest.raises(KeyError) as caught, fail_after(1):
            async with stream as results:
                _ = [result async for result in results]

        assert getattr(caught.value, "__notes__", []) == []

    @skipif_sync
    @pytest.mark.parametrize("build", [_MAP, _ORDERED], ids=["map", "ordered"])
    @pytest.mark.parametrize(("kwargs", "error", "match"), STREAM_OPTION_REJECTIONS)
    def test_rejects_bad_limit_or_buffer(self, build, kwargs, error, match):
        with pytest.raises(error, match=match):
            run(_collect, build(**kwargs))

    @pytest.mark.parametrize(("source", "build"), AWAITING_CLEANUPS)
    @async_test
    async def test_early_exit_does_not_cancel_the_source_cleanup(self, source, build):
        released: list[bool] = []

        with fail_after(1):
            async with build(source(released)) as stream:
                await anext(stream)

        assert released

    @pytest.mark.parametrize("hold", ["context", "cancel-scope"])
    @async_test
    async def test_early_exit_after_a_pause_closes_an_item_stream_in_its_task(
        self, hold
    ):
        closed: list[str] = []
        held = _gen_holding(hold, closed)
        args = (async_flat_map_unordered, [0])

        with fail_after(1):
            async with _open_flat(*args, func=lambda _: held) as stream:
                await anext(stream)
                await async_sleep(0.05)

        assert closed == [hold]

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


async def _gen_item(item: int) -> AsyncIterator[object]:
    await lowlevel.checkpoint()

    if item < 0:
        raise ValueError("call failed")

    yield item


async def _read_failure(stream: AsyncIterator[object]) -> None:
    with pytest.raises(ValueError, match="call failed"):
        await alist(stream)


def _gen_rows(closed: list[bool]) -> Iterator[int]:
    try:
        yield from range(2)
    finally:
        closed.append(True)


async def _gen_failed(gate: Event) -> AsyncIterator[int]:
    await gate.wait()
    raise ValueError("call failed")
    yield 0


async def _fail_mid_item(
    batch: Iterable[int], start_soon: StartSoon
) -> HostedStream[int, int]:
    """Reads the first row of ``batch``, then waits until a sibling stream fails."""
    gate = Event()
    stream = async_flat_map_unordered(
        lambda item: _gen_failed(gate) if item else as_async(batch),
        range(2),
        start_soon=start_soon,
        limit=2,
    )

    assert isinstance(stream, HostedStream)
    assert await anext(stream) == 0
    gate.set()
    await stream._task.done.wait()
    return stream


async def _gen_counted(item: int, count: list[int]) -> AsyncIterator[tuple[int, int]]:
    while True:
        count[item] += 1
        yield item, count[item]


async def _gen_failing_close(closes: list[str]) -> AsyncIterator[int]:
    try:
        yield 1
        await Event().wait()
    finally:
        closes.append("item")
        raise OSError("item close failed")


async def _gen_held(item: int) -> AsyncIterator[int]:
    if item:
        await Event().wait()

    yield item


ENDED_FLAT_MAPS = [
    pytest.param([1], methodcaller("aclose"), id="closed-unread"),
    pytest.param([1], alist, id="drained"),
    pytest.param([-1], _read_failure, id="failed"),
]
FLAT_MAPS = [
    pytest.param(_flat_ordered, id="ordered"),
    pytest.param(async_flat_map_unordered, id="unordered"),
]
FLAT_MAPS_AWAITING_SOURCE = [
    pytest.param(
        _flat_ordered,
        id="ordered",
        marks=strict_xfail(
            TimeoutError,
            "a source-order flat map reads a whole window from its source before it "
            "starts any item",
        ),
    ),
    pytest.param(async_flat_map_unordered, id="unordered"),
]
FLAT_MAP_READS = [0, None, 1, 4]


async def _gen_scoped(stop: int) -> AsyncIterator[int]:
    with CancelScope():
        for item in range(stop):
            yield item


class TestAsyncFlatMap:
    """Test ``async_flat_map`` in source order and in completion order."""

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @pytest.mark.parametrize("count", [1, 2], ids=["once", "twice"])
    @async_test
    async def test_a_failing_item_stream_raises_its_own_error(self, build, count):
        errors, gate, arrived = [ValueError("0"), ValueError("1")][:count], Event(), []

        async def gen_failing(item: int) -> AsyncIterator[int]:
            arrived.append(item)

            if len(arrived) == count:
                gate.set()

            await gate.wait()
            raise errors[item]
            yield item

        async with create_task_group() as tg:
            stream = build(gen_failing, range(count), start_soon=tg.start_soon, limit=2)

            with pytest.raises(ValueError, match=r"^[01]") as info, fail_after(1):
                await alist(stream)

            assert info.value in (errors[:1] if build is _flat_ordered else errors)
            await stream.aclose()

        assert sorted(arrived) == list(range(count))

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_a_failing_item_close_never_replaces_the_read_error(self, build):
        error, closes = ValueError("read failed"), []

        async with create_task_group() as tg:
            func = partial(BrokenClosable, "item", closes)
            stream = build(lambda _: func(error), [0], start_soon=tg.start_soon)

            with pytest.raises(ValueError, match="read") as info, fail_after(1):
                await alist(stream)

            assert info.value is error

            await stream.aclose()

        assert error.__notes__
        assert closes == ["item"]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_a_read_error_survives_an_item_close_that_runs_out_of_time(
        self, build
    ):
        error, closes, unwind_scope = ValueError("read failed"), [], UnwindScope(0)

        async with create_task_group() as tg:
            func = partial(_FinallyClosable, "item", closes)
            kwargs = {"start_soon": tg.start_soon, "unwind_scope": unwind_scope}
            stream = build(lambda _: func(error), [0], **kwargs)

            with pytest.raises(ValueError, match="read") as info, fail_after(1):
                await alist(stream)

            assert info.value is error
            await stream.aclose()

        assert unwind_scope.cancelled_caught
        assert closes == ["item"]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_an_early_close_raises_a_failing_item_close(self, build):
        closes: list[str] = []

        async with create_task_group() as tg:
            func = partial(_gen_failing_close, closes)
            stream = build(lambda _: func(), [0], start_soon=tg.start_soon)

            with fail_after(1):
                assert await anext(stream) == 1

            with pytest.raises(OSError, match="item"):
                await stream.aclose()

        assert closes == ["item"]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_chained_flat_maps_sharing_one_slot_complete(self, build):
        budget = Semaphore(1)

        async with create_task_group() as tg:
            options = {"start_soon": tg.start_soon, "limit": 2, "budget": budget}
            inner = build(lambda x: gen_items([x] * 3), range(4), **options)
            outer = build(lambda x: gen_items([x] * 3), inner, **options)

            with fail_after(1):
                assert sorted(await alist(outer)) == [
                    x for x in range(4) for _ in range(9)
                ]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_an_endless_item_stream_yields_its_first_result(self, build):
        closed: list[bool] = []

        async with create_task_group() as tg:
            args = (lambda _: _forever(closed), range(2))
            stream = build(*args, start_soon=tg.start_soon, limit=2)

            with fail_after(1):
                assert await anext(stream) == 0
                await stream.aclose()

        assert closed

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @pytest.mark.parametrize(
        "reads", FLAT_MAP_READS, ids=["before", "during", "after", "drained"]
    )
    @async_test
    async def test_closing_closes_the_source_and_each_opened_stream(self, build, reads):
        source, opened = AsyncPullLog([0, 1]), list[AsyncPullLog[int]]()

        def open_item(_: int) -> AsyncIterator[int]:
            opened.append(AsyncPullLog([0, 1]))
            held = aauto_close(_gen_held(1), opened[-1])
            return opened[-1] if reads is not None else held

        async with create_task_group() as tg:
            stream = build(open_item, source, start_soon=tg.start_soon, limit=2)

            with fail_after(1), move_on_after(0.05 if reads is None else inf):
                pulls = 1 if reads is None else reads
                assert len([await anext(stream) for _ in range(pulls)]) == reads

            with fail_after(1):
                await stream.aclose()

        assert bool(opened) is (reads != 0)
        assert [log.closes for log in (source, *opened)] == [1] * (1 + len(opened))

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_yields_a_ready_item_while_a_sibling_never_answers(self, build):
        with fail_after(1):
            async with create_task_group() as tg:
                stream = build(_gen_held, range(2), start_soon=tg.start_soon, limit=2)
                assert await anext(stream) == 0
                await stream.aclose()

    @pytest.mark.parametrize("build", FLAT_MAPS_AWAITING_SOURCE)
    @async_test
    async def test_yields_a_ready_item_while_the_next_source_read_waits(self, build):
        source = async_chain(_gen_held(0), _gen_held(1))

        with fail_after(1):
            async with _open_flat(build, source, limit=2) as stream:
                assert await anext(stream) == 0

    @async_test
    async def test_unordered_interleaves_endless_item_streams(self):
        count = [0, 0]

        async with create_task_group() as tg:
            func = partial(_gen_counted, count=count)
            stream = async_flat_map_unordered(func, range(2), start_soon=tg.start_soon)

            with fail_after(1):
                assert {(await anext(stream))[0] for _ in range(6)} == {0, 1}

            await stream.aclose()

    @pytest.mark.parametrize(("source", "end"), ENDED_FLAT_MAPS)
    @async_test
    async def test_an_ended_stream_stays_ended(self, source, end):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async with create_task_group() as tg:
                start_soon = tg.start_soon
                stream = async_flat_map_unordered(
                    _gen_item, source, start_soon=start_soon
                )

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
                start_soon = tg.start_soon
                stream = async_flat_map_unordered(_gen_item, [1], start_soon=start_soon)

                del stream
                gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_a_sibling_failure_closes_the_item_stream_being_read(self):
        closed: list[bool] = []

        async with create_task_group() as tg:
            with fail_after(1):
                stream = await _fail_mid_item(_gen_rows(closed), tg.start_soon)

            assert closed == [True]
            await stream.aclose()

    @async_test
    async def test_a_recorded_failure_raises_before_the_rest_of_an_item_stream(self):
        async with create_task_group() as tg:
            with fail_after(1):
                stream = await _fail_mid_item([0, 1], tg.start_soon)

            with pytest.raises(ValueError, match="call failed"):
                await anext(stream)

            await stream.aclose()

    @async_test
    async def test_an_ordered_flat_map_source_cancelled_from_within_raises(self):
        received, results = Event(), []
        source = _gen_then_cancelled(received)

        async def collect(stream: AsyncIterator[int]) -> None:
            async for result in stream:
                results.append(result)
                received.set()

        with fail_after(1):
            async with create_task_group() as tg:
                start_soon = tg.start_soon
                stream = async_flat_map(
                    _gen_doubled, source, start_soon=start_soon, limit=1
                )

                with pytest.raises(CancelledCallError):
                    await collect(stream)

        assert results == [2]

    @async_test
    async def test_unordered_flat_map_reads_a_hosted_branch_as_is(self):
        with fail_after(1):
            async with create_task_group() as tg:
                start_soon = tg.start_soon
                branch = AsyncTee(_gen_scoped(5), start_soon=start_soon).branch()
                assert _build_reads(branch, start_soon) is branch
                stream = async_flat_map_unordered(
                    _gen_doubled, branch, start_soon=start_soon, limit=2
                )
                results = [result async for result in stream]
                assert sorted(results) == [0, 2, 4, 6, 8]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_flat_map_accepts_a_scoped_source(self, build):
        with fail_after(1):
            async with create_task_group() as tg:
                start_soon = tg.start_soon
                stream = build(
                    _gen_doubled, _gen_scoped(5), start_soon=start_soon, limit=2
                )
                results = [result async for result in stream]
                assert sorted(results) == [0, 2, 4, 6, 8]

    @pytest.mark.parametrize("build", FLAT_MAPS)
    @async_test
    async def test_flat_map_raises_an_item_error_from_a_scoped_source(self, build):
        async def gen_failing(item: int) -> AsyncIterator[int]:
            if item == 3:
                raise KeyError(item)

            yield item

        with fail_after(1):
            async with create_task_group() as tg:
                start_soon = tg.start_soon
                stream = build(
                    gen_failing, _gen_scoped(5), start_soon=start_soon, limit=2
                )

                with pytest.raises(KeyError) as caught:
                    _ = [result async for result in stream]

                await stream.aclose()
                assert getattr(caught.value, "__notes__", []) == []
