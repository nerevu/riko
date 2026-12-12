# vim: sw=4:ts=4:expandtab
"""Provides internal tests for acquiring and closing execution resources."""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import partial
from threading import Barrier, Thread, get_ident
from threading import Event as ThreadEvent
from time import sleep
from typing import TYPE_CHECKING, Any
from urllib.request import urlopen

import pytest

from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    create_task_group,
    fail_after,
    get_task_context,
)
from riko.bado._util import asyncify
from riko.base._exceptions import InvalidPipelineError
from riko.definitions._context import Context
from riko.definitions._resource_definition import Resource
from riko.definitions._settings import ExecutionSettings
from riko.execution._async_execution import AsyncExecution
from riko.execution._prepared import ExecutionPlan
from riko.execution._resource_view import ResourceView
from riko.execution._sync_execution import SyncExecution
from riko.io import async_url_open
from riko.runtime._pipeline import Pipeline
from riko.runtime._resolver import dispatcher
from tests import ROUND_TRIPS, async_test, skipif_sync
from tests._execution import failing_owner
from tests._loopback import loopback_url
from tests._resources import (
    CLEANED,
    VALUE_FACTORIES,
    WRAPPED_VALUES,
    AsyncConnection,
    Connection,
    async_callable_factory,
    async_cm_factory,
    async_gen_factory,
    sync_cm_factory,
    sync_gen_factory,
    wrapped_async_cm_factory,
    wrapped_async_gen_factory,
    wrapped_sync_cm_factory,
    wrapped_sync_gen_factory,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
    from contextvars import Token

    from riko.types._resource import LifecycleFactory, ValueFactory
    from riko.types._streams import Item

_BODY = "<rss><channel><item><title>hi</title></item></channel></rss>"
_CONTENT_TYPE = "application/xml"


@contextmanager
def _needs_arg(ctx: object) -> Generator[object]:
    yield ctx


_LIFECYCLE_NEEDS_ARG = lambda: Resource.from_lifecycle(_needs_arg)


def _fail() -> object:
    raise RuntimeError("boom")


_FAILING_VALUE = Resource.from_factory(_fail, cleanup=False)


async def _afail() -> object:
    raise RuntimeError("boom")


_AFAILING_VALUE = Resource.from_factory(_afail, cleanup=False)
_SEED_VAR: ContextVar[str] = ContextVar("_SEED_VAR", default="unset")


async def async_scoped_gen_factory(credential: str | None = None):
    connection = AsyncConnection()

    with CancelScope():
        try:
            yield connection
        finally:
            await connection.aclose()


async def async_grouped_gen_factory(credential: str | None = None):
    connection = AsyncConnection()

    async with create_task_group():
        try:
            yield connection
        finally:
            await connection.aclose()


@contextmanager
def _grouping_cm() -> Generator[str]:
    try:
        yield "value"
    except GeneratorExit as closing:
        raise BaseExceptionGroup("closed", [closing]) from None


@asynccontextmanager
async def _agrouping_cm() -> AsyncGenerator[str]:
    try:
        yield "value"
    except GeneratorExit as closing:
        raise BaseExceptionGroup("closed", [closing]) from None


def _build_recording_cm(seen: list[BaseException | None]):
    @contextmanager
    def recording_cm() -> Generator[str]:
        try:
            yield "earlier"
        except BaseException as error:
            seen.append(error)
            raise
        else:
            seen.append(None)

    return recording_cm


def _build_arecording_cm(seen: list[BaseException | None]):
    @asynccontextmanager
    async def arecording_cm() -> AsyncGenerator[str]:
        try:
            yield "earlier"
        except BaseException as error:
            seen.append(error)
            raise
        else:
            seen.append(None)

    return arecording_cm


class _InterruptingCm:
    def __enter__(self) -> str:
        return "value"

    def __exit__(self, *exc_info: object) -> None:
        raise BaseExceptionGroup("interrupted", [KeyboardInterrupt()])


def _fail_cleanup() -> None:
    raise OSError("cleanup failed")


def _build_leaking_cm(own: GeneratorExit):
    @contextmanager
    def leaking_cm() -> Generator[str]:
        try:
            yield "value"
        except GeneratorExit as closing:
            raise BaseExceptionGroup("closed", [closing, own]) from None

    return leaking_cm


async def _async_open_failing_factory():
    raise RuntimeError("open failed")
    yield


async def _async_close_failing_factory():
    yield AsyncConnection()
    raise RuntimeError("cleanup failed")


LIFECYCLE_FACTORIES = [
    sync_gen_factory,
    async_gen_factory,
    sync_cm_factory,
    async_cm_factory,
    wrapped_sync_gen_factory,
    wrapped_async_gen_factory,
    wrapped_sync_cm_factory,
    wrapped_async_cm_factory,
]


class _FalsyCleanup:
    """A falsy cleanup callable: only the literal ``False`` opts out of cleanup."""

    def __init__(self) -> None:
        self.events: list[object] = []

    def __bool__(self) -> bool:
        return False

    def __call__(self, value: object) -> None:
        self.events.append(value)


class _AsyncClient:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _AsyncCloseClient:
    """A client whose only ``close()`` is an async function."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def close(self) -> None:
        self.events.append("close")


CLIENT_CLASSES = [
    pytest.param(Connection, id="sync-client"),
    pytest.param(_AsyncClient, id="async-client"),
]


def _check_opened(acquired: object, value: object | None) -> None:
    if value is None:
        assert isinstance(acquired, Connection)
    else:
        assert acquired is value

    if isinstance(acquired, Connection):
        assert acquired.opened


def _check_closed(resource, acquired: object) -> None:
    if isinstance(acquired, Connection):
        assert acquired.closed is not resource.external
        acquired.opened = True  # reopen so the same value can be acquired again


class _BadClient:
    def close(self) -> None:
        raise RuntimeError("cleanup failed")


def _acquire_twice(resource: Resource[Any]) -> list[object]:
    """Acquires ``resource`` twice in one execution, keeping each value or error."""
    outcomes: list[object] = []

    with SyncExecution() as execution:
        for _ in range(2):
            try:
                outcomes.append(execution.acquire(resource))
            except (TypeError, RuntimeError) as error:
                outcomes.append(error)

    return outcomes


async def _value() -> str:
    return "value"


def _build_awaitable() -> Awaitable[str]:
    return _value()


def _sync_http_client(url: str, events: list[str]):
    def connect():
        response = urlopen(url)  # noqa: S310
        try:
            yield response
        finally:
            response.close()
            events.append("closed")

    return connect


def _async_http_client(url: str, events: list[str]):
    async def connect():
        try:
            async with async_url_open(url) as stream:
                yield stream
        finally:
            events.append("closed")

    return connect


def _test_open_close(resource, value: object | None = None):
    acquired: object = None

    with SyncExecution() as execution:
        acquired = execution.acquire(resource)
        _check_opened(acquired, value)

    _check_closed(resource, acquired)


FAILED_ACQUISITIONS = [
    pytest.param(_LIFECYCLE_NEEDS_ARG, TypeError, id="lifecycle"),
    pytest.param(lambda: _FAILING_VALUE, RuntimeError, id="value"),
]


async def _adb(events: list[str]) -> AsyncGenerator[str]:
    try:
        yield "value"
    finally:
        events.append("cleanup")


async def _ahang(_value: object) -> None:
    await async_sleep(1)


async def _ahang_db() -> AsyncGenerator[str]:
    try:
        yield "value"
    finally:
        await async_sleep(1)


async def _acleanup(_value: object) -> None:
    pass


def _counted(produced: list[int]) -> object:
    produced.append(1)
    return object()


SYNC_ASYNC_REJECTIONS = [
    pytest.param(
        lambda produced: Resource.from_factory(
            partial(_counted, produced), cleanup=_acleanup
        ),
        "async",
        id="async-cleanup-before-producer",
    ),
    pytest.param(
        lambda _: Resource(Connection(), cleanup=_acleanup),
        "async resource cleanup",
        id="async-cleanup-of-a-value",
    ),
    pytest.param(
        lambda _: Resource(_AsyncClient()), "only close is async", id="async-only-value"
    ),
    pytest.param(
        lambda _: Resource(_AsyncCloseClient()),
        "only close is async",
        id="async-close-value",
    ),
]


def _async_cleanup(events: list[str]):
    async def acleanup(_value: object) -> None:
        events.append("cleanup")

    return acleanup


def _awaitable_cleanup(events: list[str]):
    acleanup = _async_cleanup(events)

    def cleanup(value: object) -> Awaitable[None]:
        return acleanup(value)

    return cleanup


SYNC_BRIDGED_CLEANUPS = [
    pytest.param(
        lambda events: Resource.from_lifecycle(partial(_adb, events)),
        id="async-lifecycle",
    ),
    pytest.param(
        lambda events: Resource.from_factory(_value, cleanup=_async_cleanup(events)),
        id="async-cleanup",
    ),
    pytest.param(
        lambda events: Resource.from_factory(
            _value, cleanup=_awaitable_cleanup(events)
        ),
        id="awaitable-cleanup-result",
    ),
]


SYNC_HANGING_CLEANUPS = [
    pytest.param(
        lambda: Resource.from_factory(_value, cleanup=_ahang), id="async-cleanup"
    ),
    pytest.param(lambda: Resource.from_lifecycle(_ahang_db), id="async-lifecycle"),
]


AWAITABLE_CLEANUPS = [
    pytest.param(lambda cleanup: Resource(Connection(), cleanup=cleanup), id="value"),
    pytest.param(
        lambda cleanup: Resource.from_factory(lambda: "value", cleanup=cleanup),
        id="value-factory",
    ),
]


class _DualClient:
    def __init__(self) -> None:
        self.events: list[str] = []

    def close(self) -> None:
        self.events.append("close")

    async def aclose(self) -> None:
        self.events.append("aclose")


_BRIDGED_VALUE_FACTORIES = [
    pytest.param(*row.values, id=row.id, marks=skipif_sync if row.id == "async" else ())
    for row in VALUE_FACTORIES
]

_BRIDGED_LIFECYCLE_FACTORIES = [
    pytest.param(
        f, id=f.__name__, marks=skipif_sync if f.__name__.startswith("async") else ()
    )
    for f in [*LIFECYCLE_FACTORIES, async_scoped_gen_factory, async_grouped_gen_factory]
]

_SYNC_GROUPED_CLOSES = [
    pytest.param(_grouping_cm, id="grouping_cm"),
    pytest.param(_agrouping_cm, id="async_grouping_cm", marks=skipif_sync),
    pytest.param(async_grouped_gen_factory, id="task_group", marks=skipif_sync),
]

# How the earlier context manager joins the execution: as a resource, or entered
# directly.
_SYNC_EARLIER_ENTRIES = [
    pytest.param(
        lambda execution, seen: execution.acquire(
            Resource.from_lifecycle(_build_recording_cm(seen))
        ),
        id="acquired",
    ),
    pytest.param(
        lambda execution, seen: execution.enter_context(_build_recording_cm(seen)()),
        id="entered",
    ),
]

_ASYNC_EARLIER_ENTRIES = [
    pytest.param(
        lambda execution, seen: execution.aacquire(
            Resource.from_lifecycle(_build_recording_cm(seen))
        ),
        id="acquired",
    ),
    pytest.param(
        lambda execution, seen: execution.enter_async_context(
            _build_arecording_cm(seen)()
        ),
        id="entered",
    ),
]

_ASYNC_GROUPED_CLOSES = [
    pytest.param(_grouping_cm, id="grouping_cm"),
    pytest.param(_agrouping_cm, id="async_grouping_cm"),
    pytest.param(async_grouped_gen_factory, id="task_group"),
]

_ASYNC_LIFECYCLE_FACTORIES = [
    *LIFECYCLE_FACTORIES,
    *(
        pytest.param(f, id=f.__name__)
        for f in [async_scoped_gen_factory, async_grouped_gen_factory]
    ),
]


async def _aacquire_twice(resource: Resource[Any]) -> list[object]:
    """Acquires ``resource`` twice in an async execution, keeping each outcome."""
    outcomes: list[object] = []

    async with AsyncExecution() as execution:
        for _ in range(2):
            try:
                outcomes.append(await execution.aacquire(resource))
            except (TypeError, RuntimeError) as error:
                outcomes.append(error)

    return outcomes


async def _async_test_open_close(resource, value: object | None = None):
    acquired: object = None

    async with AsyncExecution() as execution:
        acquired = await execution.aacquire(resource)
        _check_opened(acquired, value)

    _check_closed(resource, acquired)


AFAILED_ACQUISITIONS = [
    pytest.param(_LIFECYCLE_NEEDS_ARG, TypeError, id="lifecycle"),
    pytest.param(lambda: _AFAILING_VALUE, RuntimeError, id="value"),
]

ASYNC_NATIVE_CLOSES = [
    pytest.param(_DualClient, ["aclose"], id="dual-client-aclose"),
    pytest.param(_AsyncCloseClient, ["close"], id="async-close"),
]

HTTP_CLIENTS = [
    pytest.param(_sync_http_client, b"<item>", id="sync-client"),
    pytest.param(_async_http_client, "<item>", id="async-client"),
]


@asynccontextmanager
async def _service() -> AsyncGenerator[str]:
    yield "svc"


class _ContextBoundSeed:
    """Sets a context variable when opened and resets it when closed."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.token: Token[str] | None = None

    async def _gen(self) -> AsyncGenerator[int]:
        for item in range(3):
            yield item

    def __aiter__(self) -> AsyncGenerator[int]:
        self.token = _SEED_VAR.set("set")
        return self._gen()

    async def aclose(self) -> None:
        assert self.token is not None
        _SEED_VAR.reset(self.token)
        self.events.append("seed")


SEED_CONTEXT_RESOURCES = [
    pytest.param(_service, id="lifecycle"),
    pytest.param(Resource.from_factory(str, cleanup=False), id="factory"),
]


def _build_exit_failing(tag: str) -> LifecycleFactory[str]:
    def lifecycle() -> Generator[str]:
        try:
            yield tag
        finally:
            raise RuntimeError(f"{tag} exit failed")

    return lifecycle


def _pass_item(item: Item, a: str, b: str) -> Item:
    return item


def _fail_second_item(item: Item, a: str, b: str) -> Item:
    if item.get("x") == 1:
        raise ValueError("step failed")

    return item


def _build_exit_failing_pipeline(fn: Callable[..., Item]) -> Pipeline:
    return (
        Pipeline()
        .map(fn, resources=("a", "b"))
        .with_resource("a", _build_exit_failing("a"))
        .with_resource("b", _build_exit_failing("b"))
        .with_execution(executor="inline")
    )


def _read_run(pipeline: Pipeline, early: bool) -> None:
    with pipeline.open(iter([{"x": 0}, {"x": 1}])) as run:
        for _ in run:
            if early:
                break


async def _aread_run(pipeline: Pipeline, early: bool) -> None:
    async with pipeline.open(iter([{"x": 0}, {"x": 1}])) as run:
        async for _ in run:
            if early:
                break


def _get_context_chain(error: BaseException | None) -> list[str]:
    chain = []

    while error is not None:
        chain.append(str(error) or type(error).__name__)
        error = error.__context__

    return chain


# A run whose two resources both fail to exit: read to the end, left at the first item,
# or stopped by a failing step. Each exit failure chains to the one before it.
EXIT_FAILURE_CHAINS = [
    pytest.param(_pass_item, False, [], id="exhausted"),
    pytest.param(_pass_item, True, ["GeneratorExit"], id="early-break"),
    pytest.param(_fail_second_item, False, ["step failed"], id="failing-step"),
]


class TestResourceAcquisition:
    def test_sync_cleanup_closes_a_dual_client_with_close(self) -> None:
        client = _DualClient()

        with SyncExecution() as execution:
            execution.acquire(Resource(client))

        assert client.events == ["close"]

    @pytest.mark.parametrize(("build", "error"), FAILED_ACQUISITIONS)
    def test_failed_acquisition_is_memoized(self, build, error) -> None:
        """A failed factory runs once; a second acquire replays the same error."""
        first, second = _acquire_twice(build())
        assert isinstance(first, error)
        assert second is first

    @skipif_sync
    def test_awaitable_from_sync_factory_is_awaited(self) -> None:
        resource = Resource.from_factory(_build_awaitable, cleanup=False)
        assert _acquire_twice(resource) == ["value", "value"]

    @pytest.mark.parametrize("client_class", CLIENT_CLASSES)
    def test_sync_acquire_external_resource_is_borrowed(
        self, client_class: type[Connection | _AsyncClient]
    ) -> None:
        client = client_class()

        with SyncExecution() as execution:
            acquired = execution.acquire(Resource.from_external(client))
            assert acquired is client

        assert client.closed is False

    def test_sync_acquire_value_factory_without_cleanup(self) -> None:
        client = Connection()

        with SyncExecution() as execution:
            acquired = execution.acquire(
                Resource.from_factory(lambda: client, cleanup=False)
            )
            assert acquired is client

        assert client.closed is False

    def test_sync_acquire_factory_cleanup_is_authoritative(self) -> None:
        client = Connection()
        events: list[str] = []

        with SyncExecution() as execution:
            execution.acquire(
                Resource.from_factory(
                    lambda: client, cleanup=lambda _: events.append("x")
                )
            )

        assert events == ["x"]
        assert client.closed is False

    def test_sync_acquire_runs_a_falsy_cleanup_callable(self) -> None:
        cleanup = _FalsyCleanup()

        with SyncExecution() as execution:
            execution.acquire(Resource.from_factory(lambda: "value", cleanup=cleanup))

        assert cleanup.events == ["value"]

    def test_sync_acquire_is_single_flight(self) -> None:
        calls: list[int] = []
        first, second = float("nan"), float("nan")

        def make() -> object:
            calls.append(1)
            return object()

        with SyncExecution() as execution:
            resource = Resource.from_factory(make, cleanup=False)
            first = execution.acquire(resource)
            second = execution.acquire(resource)

        assert first is second
        assert len(calls) == 1

    def test_sync_partial_acquisition_unwinds(self) -> None:
        client = Connection()

        def run() -> None:
            with SyncExecution() as execution:
                execution.acquire(Resource(client))
                execution.acquire(_FAILING_VALUE)

        with pytest.raises(RuntimeError, match="boom"):
            run()

        assert client.closed is True

    def test_factory_receives_mutable_arguments(self):
        received: dict[str, Any] = {}
        client = Connection()

        def factory(*args: object, **kwargs: object):
            received.update(args=args, kwargs=kwargs)
            yield object()

        resource = Resource.from_factory(
            factory, ["arg"], client, headers={"accept": ["json"]}
        )

        with SyncExecution() as execution:
            execution.acquire(resource)

        tags, passed_client = received["args"]
        headers = received["kwargs"]["headers"]
        assert tags == ["arg"]
        assert passed_client is client
        assert isinstance(headers, dict)
        assert headers["accept"] == ["json"]

    @pytest.mark.parametrize(("fixture", "kwargs"), WRAPPED_VALUES)
    def test_owned_and_external_resources_wrap_a_value(self, fixture, kwargs, request):
        value = request.getfixturevalue(fixture)
        CLEANED.clear()
        _test_open_close(Resource(value, **kwargs), value)
        _test_open_close(Resource.from_external(value), value)
        assert CLEANED == ([value] if kwargs else [])

    def test_context_borrows_an_external_resource(self, external_resource):
        context = Context().with_resource("value", external_resource)
        _test_open_close(context.resources["value"])

    def test_context_manager_lifecycle_opens_and_closes(self, sync_contextmanager):
        _test_open_close(Resource.from_lifecycle(sync_contextmanager))

    @pytest.mark.parametrize("factory", _BRIDGED_LIFECYCLE_FACTORIES)
    def test_lifecycle_factory_opens_and_closes[T](self, factory: LifecycleFactory[T]):
        context = Context().with_resource("factory", factory)
        _test_open_close(context.resources["factory"])
        _test_open_close(Resource.from_lifecycle(factory))
        _test_open_close(Resource.from_factory(factory))

    @pytest.mark.parametrize(("factory", "cleanup"), _BRIDGED_VALUE_FACTORIES)
    def test_value_factory_opens_and_closes[T](self, factory: ValueFactory[T], cleanup):
        _test_open_close(Resource.from_factory(factory, cleanup=cleanup))

    @pytest.mark.simulated_network
    def test_sync_external_http_client_cleaned_up_on_failure(self) -> None:
        events: list[str] = []

        def run() -> None:
            with (
                loopback_url(_BODY, content_type=_CONTENT_TYPE) as url,
                SyncExecution() as execution,
            ):
                execution.acquire(
                    Resource.from_lifecycle(_sync_http_client(url, events))
                )
                execution.acquire(_FAILING_VALUE)

        with pytest.raises(RuntimeError, match="boom"):
            run()

        assert events == ["closed"]

    @pytest.mark.parametrize(("build", "match"), SYNC_ASYNC_REJECTIONS)
    def test_sync_acquire_rejects_an_async_resource(self, build, match) -> None:
        """A sync execution refuses async-only resources before producing a value."""
        produced: list[int] = []

        with SyncExecution() as execution:
            resource = build(produced)

            with pytest.raises(InvalidPipelineError, match=match):
                execution.acquire(resource)

        assert produced == []

    @pytest.mark.parametrize("build", AWAITABLE_CLEANUPS)
    def test_sync_cleanup_rejects_an_awaitable_cleanup_result(self, build) -> None:
        events: list[str] = []

        with (
            pytest.raises(InvalidPipelineError, match="async resource cleanup"),
            SyncExecution() as execution,
        ):
            execution.acquire(build(_awaitable_cleanup(events)))

        assert events == []

    @skipif_sync
    @pytest.mark.parametrize("build", SYNC_BRIDGED_CLEANUPS)
    def test_sync_bridges_the_cleanup_of_an_async_produced_value(self, build) -> None:
        events: list[str] = []
        acquired = None

        with SyncExecution() as execution:
            acquired = execution.acquire(build(events))
            assert events == []

        assert acquired == "value"
        assert events == ["cleanup"]

    @skipif_sync
    @pytest.mark.simulated_network
    def test_sync_external_async_http_client_bridged(self) -> None:
        events: list[str] = []

        with loopback_url(_BODY, content_type=_CONTENT_TYPE) as url:
            with SyncExecution() as execution:
                execution.acquire(
                    Resource.from_lifecycle(_async_http_client(url, events))
                )
                assert events == []

            assert events == ["closed"]

    @pytest.mark.parametrize("enter_earlier", _SYNC_EARLIER_ENTRIES)
    @pytest.mark.parametrize("factory", _SYNC_GROUPED_CLOSES)
    def test_closing_early_passes_the_close_past_a_grouping_resource(
        self, factory, enter_earlier
    ) -> None:
        closing, seen = GeneratorExit(), []
        execution = SyncExecution()
        enter_earlier(execution, seen)
        execution.acquire(Resource.from_lifecycle(factory))
        assert not execution.close(GeneratorExit, closing, None)
        (received,) = seen
        assert received is closing

    def test_sync_acquire_lone_cleanup_error_raises_bare(self) -> None:
        execution = SyncExecution()
        execution.acquire(Resource(_BadClient()))

        with pytest.raises(RuntimeError, match="cleanup failed"):
            execution.close()

    def test_closing_early_raises_a_grouped_generator_exit_of_its_own(self) -> None:
        closing, own = GeneratorExit(), GeneratorExit("own")
        execution = SyncExecution()
        execution.acquire(Resource.from_lifecycle(_build_leaking_cm(own)))

        with pytest.raises(BaseExceptionGroup) as info:
            execution.close(GeneratorExit, closing, None)

        assert info.value.exceptions == (own,)

    def test_closing_notes_cleanup_failures_on_a_base_exception_group(self) -> None:
        execution = SyncExecution()
        execution.queue_callback(_fail_cleanup)
        execution.acquire(Resource.from_lifecycle(_InterruptingCm()))

        with pytest.raises(BaseExceptionGroup) as info:
            execution.close()

        notes = getattr(info.value, "__notes__", [])
        assert any("cleanup failed" in note for note in notes)

    @pytest.mark.parametrize(("fn", "early", "tail"), EXIT_FAILURE_CHAINS)
    def test_a_run_raises_every_failing_resource_exit_in_order(self, fn, early, tail):
        pipeline = _build_exit_failing_pipeline(fn)

        with pytest.raises(RuntimeError) as info:
            _read_run(pipeline, early)

        chain = _get_context_chain(info.value)
        assert chain == ["a exit failed", "b exit failed", *tail]

    @skipif_sync
    @pytest.mark.parametrize("build", SYNC_HANGING_CLEANUPS)
    def test_closing_early_raises_a_recorded_cleanup_failure(self, build) -> None:
        execution = SyncExecution(settings=ExecutionSettings(shutdown_timeout=0.05))
        execution.acquire(build())
        execution.acquire(Resource.from_lifecycle(_grouping_cm))

        with pytest.raises(TimeoutError):
            execution.close(GeneratorExit, GeneratorExit(), None)

    @skipif_sync
    def test_sync_bridged_lifecycle_open_error_raises(self) -> None:
        resource = Resource.from_lifecycle(_async_open_failing_factory)

        with (
            pytest.raises(RuntimeError, match="open failed"),
            SyncExecution() as execution,
        ):
            execution.acquire(resource)

    @skipif_sync
    def test_sync_bridged_lifecycle_cleanup_error_raises_bare(self) -> None:
        execution = SyncExecution()
        execution.acquire(Resource.from_lifecycle(_async_close_failing_factory))

        with pytest.raises(RuntimeError, match="cleanup failed"):
            execution.close()

    @skipif_sync
    @pytest.mark.parametrize("build", SYNC_HANGING_CLEANUPS)
    def test_sync_bridged_cleanup_expiry_is_raised_at_exit(self, build) -> None:
        settings = ExecutionSettings(shutdown_timeout=0.05)

        with pytest.raises(TimeoutError), SyncExecution(settings=settings) as execution:
            execution.acquire(build())

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="single-flight acquisition across threads is not yet implemented",
    )
    @pytest.mark.timeout(2)
    def test_sync_acquire_is_single_flight_across_threads(self) -> None:
        calls: list[int] = []
        results: list[object] = []
        barrier, entered, gate = Barrier(2), ThreadEvent(), ThreadEvent()

        def make() -> object:
            calls.append(1)
            entered.set()
            gate.wait(timeout=1)
            return object()

        with SyncExecution() as execution:
            resource = Resource.from_factory(make, cleanup=False)

            def grab() -> None:
                barrier.wait(timeout=1)
                results.append(execution.acquire(resource))

            threads = [Thread(target=grab, daemon=True) for _ in range(2)]

            for thread in threads:
                thread.start()

            assert entered.wait(timeout=1)
            sleep(0.05)
            gate.set()

            for thread in threads:
                thread.join(timeout=1)

            assert not any(thread.is_alive() for thread in threads)

        assert len(calls) == 1
        assert len(results) == 2
        assert results[0] is results[1]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="resolving a resource's credential reference for its factory is not "
        "yet implemented",
    )
    def test_sync_acquire_passes_a_credential_reference_to_its_factory(self) -> None:
        received: dict[str, object] = {}

        def factory(credential: object = None) -> Generator[object]:
            received["credential"] = credential
            yield object()

        resource = Resource.from_lifecycle(factory, credential="microsoft/cif")

        with SyncExecution() as execution:
            execution.acquire(resource)

        assert received["credential"] is not None


async_connection = pytest.fixture(async_callable_factory)


def _close_sync(closes: list[object], value: object) -> None:
    closes.append(value)


async def _close_async(closes: list[object], value: object) -> None:
    closes.append(value)


async def _close_after_an_await(closes: list[object], value: object) -> None:
    await async_sleep(0)
    closes.append(value)


CANCELLED_OPEN_CLEANUPS = [
    pytest.param(_close_sync, id="sync"),
    pytest.param(_close_async, id="async"),
    pytest.param(_close_after_an_await, id="async-awaiting"),
]


class TestAsyncResourceAcquisition:
    @pytest.mark.parametrize("enter_earlier", _ASYNC_EARLIER_ENTRIES)
    @pytest.mark.parametrize("factory", _ASYNC_GROUPED_CLOSES)
    @async_test
    async def test_closing_early_passes_the_close_past_a_grouping_resource(
        self, factory, enter_earlier
    ):
        closing, seen = GeneratorExit(), []
        execution = AsyncExecution()
        await enter_earlier(execution, seen)
        await execution.aacquire(Resource.from_lifecycle(factory))
        assert not await execution.__aexit__(GeneratorExit, closing, None)
        (received,) = seen
        assert received is closing

    @pytest.mark.parametrize("build", AWAITABLE_CLEANUPS)
    @async_test
    async def test_async_cleanup_awaits_an_awaitable_cleanup_result(self, build):
        events: list[str] = []

        async with AsyncExecution() as execution:
            await execution.aacquire(build(_awaitable_cleanup(events)))

        assert events == ["cleanup"]

    @async_test
    async def test_async_value_cleanup_awaits_after_a_failing_resource(self):
        fire, released, events = Event(), Event(), []

        async def acleanup(_value: object) -> None:
            await async_sleep(0)
            events.append("cleanup")

        async def run() -> None:
            owner = Resource.from_lifecycle(partial(failing_owner, fire, released))

            async with AsyncExecution() as execution:
                await execution.aacquire(owner)
                await execution.aacquire(Resource(Connection(), cleanup=acleanup))
                fire.set()
                await released.wait()

        with fail_after(1), pytest.raises(ExceptionGroup) as info:
            await run()

        assert info.group_contains(RuntimeError, match="child failed")
        assert events == ["cleanup"]

    @pytest.mark.parametrize(("build", "expected"), ASYNC_NATIVE_CLOSES)
    @async_test
    async def test_async_cleanup_closes_an_owned_value_natively(self, build, expected):
        client = build()

        async with AsyncExecution() as execution:
            await execution.aacquire(Resource(client))

        assert client.events == expected

    @async_test
    async def test_async_waiter_acquires_after_the_first_acquisition_is_cancelled(
        self,
    ) -> None:
        """A waiter retries the acquisition it waited on once that one is cancelled."""
        started, waiting, never = Event(), Event(), Event()
        calls: list[int] = []
        scopes: list[CancelScope] = []
        outcomes: list[object] = []

        async def connect() -> str:
            calls.append(len(calls))

            if len(calls) == 1:
                started.set()
                await never.wait()

            return "value"

        async def first() -> None:
            with CancelScope() as scope:
                scopes.append(scope)
                await execution.aacquire(resource)

        async def second() -> None:
            waiting.set()
            outcomes.append(await execution.aacquire(resource))

        resource = Resource.from_factory(connect, cleanup=False)

        with fail_after(1):
            async with AsyncExecution() as execution, create_task_group() as group:
                group.start_soon(first)
                await started.wait()
                group.start_soon(second)
                await waiting.wait()
                scopes[0].cancel()

        assert (outcomes, calls) == (["value"], [0, 1])

    @async_test
    async def test_async_waiter_enters_a_lifecycle_after_the_first_entry_is_cancelled(
        self,
    ) -> None:
        started, waiting, never = Event(), Event(), Event()
        calls: list[int] = []
        scopes: list[CancelScope] = []
        outcomes: list[object] = []

        @asynccontextmanager
        async def connect() -> AsyncGenerator[str]:
            calls.append(len(calls))

            if len(calls) == 1:
                started.set()
                await never.wait()

            yield "value"

        async def first() -> None:
            with CancelScope() as scope:
                scopes.append(scope)
                await execution.aacquire(resource)

        async def second() -> None:
            waiting.set()
            outcomes.append(await execution.aacquire(resource))

        resource = Resource.from_lifecycle(connect)

        with fail_after(1):
            async with AsyncExecution() as execution, create_task_group() as group:
                group.start_soon(first)
                await started.wait()
                group.start_soon(second)
                await waiting.wait()
                scopes[0].cancel()

        assert (outcomes, calls) == (["value"], [0, 1])

    @async_test
    async def test_a_lifecycle_entered_for_a_cancelled_caller_is_kept(self) -> None:
        calls: list[int] = []
        caller = CancelScope()

        @asynccontextmanager
        async def connect() -> AsyncGenerator[str]:
            calls.append(len(calls))
            caller.cancel()
            yield "value"

        resource = Resource.from_lifecycle(connect)

        with fail_after(1):
            async with AsyncExecution() as execution:
                with caller:
                    await execution.aacquire(resource)

                assert caller.cancelled_caught
                assert await execution.aacquire(resource) == "value"

        assert calls == [0]

    @async_test
    async def test_a_run_closes_its_seed_before_its_node_resource_exits(self) -> None:
        events: list[str] = []

        @asynccontextmanager
        async def service() -> AsyncGenerator[str]:
            try:
                yield "svc"
            finally:
                events.append("resource")

        async def seed() -> AsyncGenerator[int]:
            try:
                for item in range(3):
                    yield item
            finally:
                events.append("seed")

        def use(item: Item, *, svc: str) -> Item:
            return {"n": item, "svc": svc}

        resourced = Pipeline().with_resource("svc", service)
        pipeline = resourced.map(use, resources={"svc": "svc"})
        plan = ExecutionPlan.from_workflow(pipeline.workflow, dispatcher)
        context, settings = pipeline.context, pipeline.settings

        with fail_after(1):
            async with AsyncExecution(context, settings=settings) as execution:
                envelopes = await execution.abuild_envelope_stream(plan, seed=seed())
                await anext(envelopes)

        assert events == ["seed", "resource"]

    @pytest.mark.parametrize("close", CANCELLED_OPEN_CLEANUPS)
    @async_test
    async def test_a_cancelled_open_closes_the_value_its_sync_factory_returns(
        self, close: Callable[[list[object], object], Awaitable[None] | None]
    ) -> None:
        entered, release = ThreadEvent(), ThreadEvent()
        made: list[object] = []
        closes: list[object] = []

        def factory() -> object:
            entered.set()
            release.wait()
            made.append(object())
            return made[0]

        def use(item: Item, *, svc: object) -> Item:
            return {"n": item}

        resource = Resource.from_factory(factory, cleanup=partial(close, closes))
        resourced = Pipeline().with_resource("svc", resource)
        pipeline = resourced.map(use, resources={"svc": "svc"})

        async def run() -> None:
            async with pipeline.open([1]) as stream:
                await anext(stream)

        with fail_after(1):
            async with create_task_group() as group:
                group.start_soon(run)
                await asyncify(entered.wait)
                group.cancel_scope.cancel()
                release.set()

        assert len(closes) == 1
        assert closes == made

    @async_test
    async def test_a_cancelled_open_releases_a_resource_entered_before_a_grouping_one(
        self,
    ) -> None:
        events: list[str] = []
        entered, release = Event(), Event()

        @asynccontextmanager
        async def first() -> AsyncGenerator[str]:
            try:
                yield "first"
            finally:
                await async_sleep(0)
                events.append("first")

        @asynccontextmanager
        async def grouping() -> AsyncGenerator[str]:
            async with create_task_group():
                entered.set()

                with CancelScope(shield=True):
                    await release.wait()

                try:
                    yield "grouping"
                finally:
                    await async_sleep(0)
                    events.append("grouping")

        def use(item: Item, *, a: str, b: str) -> Item:
            return {"n": item}

        resourced = Pipeline().with_resource("a", first).with_resource("b", grouping)
        pipeline = resourced.map(use, resources={"a": "a", "b": "b"})

        async def run() -> None:
            async with pipeline.open([1]) as stream:
                await anext(stream)

        with fail_after(1):
            async with create_task_group() as group:
                group.start_soon(run)
                await entered.wait()
                group.cancel_scope.cancel()
                release.set()

        assert events == ["grouping", "first"]

    @pytest.mark.parametrize("resource", SEED_CONTEXT_RESOURCES)
    @async_test
    async def test_a_run_closes_its_seed_in_the_context_it_was_opened_in(
        self, resource: Any
    ) -> None:
        events: list[str] = []

        def use(item: Item, *, svc: str) -> Item:
            return {"n": item, "svc": svc}

        resourced = Pipeline().with_resource("svc", resource)
        pipeline = resourced.map(use, resources={"svc": "svc"})

        with fail_after(1):
            async with pipeline.open(_ContextBoundSeed(events)) as stream:
                await anext(stream)

        assert (events, _SEED_VAR.get()) == (["seed"], "unset")

    @async_test
    async def test_getting_a_task_context_outside_a_task_raises(self) -> None:
        loop = asyncio.get_running_loop()
        raised: asyncio.Future[RuntimeError] = loop.create_future()

        def callback() -> None:
            try:
                get_task_context()
            except RuntimeError as error:
                raised.set_result(error)

        loop.call_soon(callback)
        assert "No task is running" in str(await raised)

    @async_test
    async def test_closing_with_a_cancellation_never_suppresses_it(self) -> None:
        reached: list[str] = []

        with fail_after(1), CancelScope() as scope:
            async with AsyncExecution() as execution:
                grouped = Resource.from_lifecycle(async_grouped_gen_factory)
                await execution.aacquire(grouped)
                scope.cancel()
                await Event().wait()

            reached.append("after the execution")

        assert scope.cancelled_caught
        assert reached == []

    @pytest.mark.parametrize(("build", "error"), AFAILED_ACQUISITIONS)
    @async_test
    async def test_async_failed_acquisition_is_memoized(self, build, error) -> None:
        """A failed factory runs once; a second acquire replays the same error."""
        first, second = await _aacquire_twice(build())
        assert isinstance(first, error)
        assert second is first

    @async_test
    async def test_async_awaitable_from_sync_factory_is_awaited(self) -> None:
        resource = Resource.from_factory(_build_awaitable, cleanup=False)
        assert await _aacquire_twice(resource) == ["value", "value"]

    @pytest.mark.parametrize("client_class", CLIENT_CLASSES)
    @async_test
    async def test_async_acquire_external_resource_is_borrowed(
        self, client_class: type[Connection | _AsyncClient]
    ) -> None:
        client = client_class()

        async with AsyncExecution() as execution:
            acquired = await execution.aacquire(Resource.from_external(client))
            assert acquired is client

        assert client.closed is False

    # Sync twin: test_owned_and_external_resources_wrap_a_value[closable]
    @async_test
    async def test_async_acquire_owned_value_closes(self) -> None:
        client = _AsyncClient()

        async with AsyncExecution() as execution:
            await execution.aacquire(Resource(client))

        assert client.closed is True

    @async_test
    async def test_async_worker_adapts_sync_lifecycle_off_loop(self) -> None:
        threads: dict[str, int] = {}

        def db():
            threads["enter"] = get_ident()
            try:
                yield "value"
            finally:
                threads["exit"] = get_ident()

        loop_thread = get_ident()

        async with AsyncExecution() as execution:
            acquired = await execution.aacquire(Resource.from_lifecycle(db))
            assert acquired == "value"

        assert threads["enter"] != loop_thread
        assert threads["exit"] != loop_thread

    @async_test
    async def test_async_worker_adapts_sync_factory_and_cleanup_off_loop(self) -> None:
        threads: dict[str, int] = {}

        def make() -> str:
            threads["factory"] = get_ident()
            return "value"

        def cleanup(value: str) -> None:
            threads["cleanup"] = get_ident()

        loop_thread = get_ident()

        async with AsyncExecution() as execution:
            acquired = await execution.aacquire(
                Resource.from_factory(make, cleanup=cleanup)
            )
            assert acquired == "value"

        assert threads["factory"] != loop_thread
        assert threads["cleanup"] != loop_thread

    @async_test
    async def test_async_worker_adapts_owned_sync_close_off_loop(self) -> None:
        threads: dict[str, int] = {}

        class _Recording:
            def close(self) -> None:
                threads["close"] = get_ident()

        client = _Recording()
        loop_thread = get_ident()

        async with AsyncExecution() as execution:
            acquired = await execution.aacquire(Resource(client))
            assert acquired is client

        assert threads["close"] != loop_thread

    @async_test
    async def test_async_acquire_runs_a_falsy_cleanup_callable(self) -> None:
        cleanup = _FalsyCleanup()

        async with AsyncExecution() as execution:
            await execution.aacquire(
                Resource.from_factory(lambda: "value", cleanup=cleanup)
            )

        assert cleanup.events == ["value"]

    @async_test
    async def test_async_acquire_is_single_flight(self) -> None:
        calls: list[int] = []
        results: list[object] = []
        gate = Event()

        async def make() -> object:
            calls.append(1)
            await gate.wait()
            return object()

        async with AsyncExecution() as execution:
            resource = Resource.from_factory(make, cleanup=False)

            async def grab() -> None:
                results.append(await execution.aacquire(resource))

            with fail_after(1):
                async with create_task_group() as tg:
                    tg.start_soon(grab)
                    tg.start_soon(grab)
                    await async_sleep(0)
                    gate.set()

        assert len(calls) == 1
        assert results[0] is results[1]

    @pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
    @async_test
    async def test_async_owned_value_cleanup_is_authoritative(self, is_async) -> None:
        client = Connection()
        events: list[str] = []

        async def acleanup(_: object) -> None:
            events.append("x")

        cleanup = acleanup if is_async else lambda _: events.append("x")

        async with AsyncExecution() as execution:
            await execution.aacquire(Resource(client, cleanup=cleanup))

        assert events == ["x"]
        assert client.closed is False

    @pytest.mark.simulated_network
    @pytest.mark.parametrize(("client", "marker"), HTTP_CLIENTS)
    @async_test
    async def test_external_http_client_under_async_execution(
        self, client, marker
    ) -> None:
        events: list[str] = []

        with loopback_url(_BODY, content_type=_CONTENT_TYPE) as url:
            async with AsyncExecution() as execution:
                response = await execution.aacquire(
                    Resource.from_lifecycle(client(url, events))
                )
                assert marker in response.read()
                assert events == []

            assert events == ["closed"]

    @pytest.mark.parametrize("factory", _ASYNC_LIFECYCLE_FACTORIES)
    @async_test
    async def test_lifecycle_factory_opens_and_closes[T](
        self, factory: LifecycleFactory[T]
    ):
        context = Context().with_resource("factory", factory)
        await _async_test_open_close(context.resources["factory"])
        await _async_test_open_close(Resource.from_lifecycle(factory))
        await _async_test_open_close(Resource.from_factory(factory))

    @pytest.mark.parametrize(("factory", "cleanup"), VALUE_FACTORIES)
    @async_test
    async def test_value_factory_opens_and_closes[T](
        self, factory: ValueFactory[T], cleanup
    ):
        await _async_test_open_close(Resource.from_factory(factory, cleanup=cleanup))

    @async_test
    async def test_async_constructors_open_and_close(
        self,
        async_connection: AsyncConnection,
        async_contextmanager: AbstractAsyncContextManager[AsyncConnection],
    ):
        await _async_test_open_close(Resource(async_connection), async_connection)

        external = Resource.from_external(async_connection)
        await _async_test_open_close(external, async_connection)

        lifecycle = Resource.from_lifecycle(async_contextmanager)
        await _async_test_open_close(lifecycle)

    @async_test
    async def test_async_acquire_cleanup_on_failure(self) -> None:
        events: list[str] = []

        async def db():
            try:
                yield "value"
            finally:
                events.append("close")

        async def fail() -> None:
            async with AsyncExecution() as execution:
                await execution.aacquire(Resource.from_lifecycle(db))
                raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            await fail()

        assert events == ["close"]

    @async_test
    async def test_closing_early_raises_a_grouped_generator_exit_of_its_own(self):
        closing, own = GeneratorExit(), GeneratorExit("own")
        execution = AsyncExecution()
        await execution.aacquire(Resource.from_lifecycle(_build_leaking_cm(own)))

        with pytest.raises(BaseExceptionGroup) as info:
            await execution.__aexit__(GeneratorExit, closing, None)

        assert info.value.exceptions == (own,)

    @async_test
    async def test_closing_notes_cleanup_failures_on_a_base_exception_group(self):
        execution = AsyncExecution()
        execution.queue_callback(_fail_cleanup)
        await execution.aacquire(Resource.from_lifecycle(_InterruptingCm()))

        with pytest.raises(BaseExceptionGroup) as info:
            await execution.__aexit__(None, None, None)

        notes = getattr(info.value, "__notes__", [])
        assert any("cleanup failed" in note for note in notes)

    @pytest.mark.parametrize(("fn", "early", "tail"), EXIT_FAILURE_CHAINS)
    @async_test
    async def test_a_run_raises_every_failing_resource_exit_in_order(
        self, fn, early, tail
    ):
        pipeline = _build_exit_failing_pipeline(fn)

        with pytest.raises(RuntimeError) as info:
            await _aread_run(pipeline, early)

        chain = _get_context_chain(info.value)
        assert chain == ["a exit failed", "b exit failed", *tail]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="an async execution enters and exits a sync lifecycle resource on "
        "whichever worker threads are free, so a thread-bound client can be closed "
        "on a thread other than the one that opened it",
    )
    @async_test
    async def test_async_sync_lifecycle_resource_exits_on_its_entry_thread(
        self,
    ) -> None:
        threads: dict[str, int] = {}
        started, release = ThreadEvent(), ThreadEvent()

        def lifecycle() -> Generator[str]:
            threads["enter"] = get_ident()

            try:
                yield "client"
            finally:
                threads["exit"] = get_ident()

        def occupy() -> None:
            started.set()
            release.wait()

        async def aoccupy() -> None:
            await asyncify(occupy)

        with fail_after(1):
            async with create_task_group() as tg:
                try:
                    async with AsyncExecution() as execution:
                        await execution.aacquire(Resource.from_lifecycle(lifecycle))
                        tg.start_soon(aoccupy)

                        while not started.is_set():
                            await async_sleep(0.01)
                finally:
                    release.set()

        assert threads["exit"] == threads["enter"]


class TestResourceView:
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_resource_view_can_be_copied(self, round_trip):
        assert dict(round_trip(ResourceView({"db": 1}))) == {"db": 1}

    def test_resource_view_counts_its_bindings(self):
        assert len(ResourceView({"db": 1, "cache": 2})) == 2
