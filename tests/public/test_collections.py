# vim: sw=4:ts=4:expandtab
"""
Provides pipeline collection tests.
"""

from collections.abc import Awaitable, Callable, Iterable, Iterator
from multiprocessing.dummy import Pool as ThreadPool
from operator import itemgetter
from time import perf_counter, sleep
from typing import Any, cast

import pytest

from riko._iterutils import noop
from riko._pubsub import async_hub, sync_hub
from riko.bado._backend import async_sleep, create_task_group, run
from riko.bado._util import gather_results
from riko.collections import (
    CONVERSION_FUNCS,
    AsyncPipe,
    Executor,
    PipeState,
    SyncCollection,
    SyncPipe,
    Targets,
    export,
)
from riko.exceptions import PubSubError, ReceiverUnavailableError, ReceiveTimeoutError
from riko.ext.names import ModuleName, normalize_module_name
from riko.modules.send import async_pipe as async_send
from riko.paths import get_path
from riko.types._guards import is_stateful_item
from riko.types._sentinels import StreamState
from riko.types._streams import Item, ItemOrValue, Items
from riko.types.modules import (
    ItemBuilderConf,
    ParsedParam,
    ReceiveConf,
    StrReplaceConf,
    StrReplaceConfRule,
)
from tests import PipeBuilder, skipif_issync

value = "once is 1x,twice is 2x,thrice is 3x"
attrs = ParsedParam({"key": "content", "value": value})
builder_conf = ItemBuilderConf({"attrs": attrs})
recv_conf = ReceiveConf({"wait": 0.001, "max_wait": 2})
strr_conf = StrReplaceConf({"rule": StrReplaceConfRule(find="is", replace="was")})


async def _gather_pubsub(sender: AsyncPipe, *receivers: AsyncPipe) -> list[Items]:
    results = await gather_results([*receivers, sender])
    return [list(result) for result in results]


async def _drain_ghost(sender: AsyncPipe) -> Items:
    return [item async for item in sender]


async def _paced_publish(
    name: str, items: list[Item], interval: float
) -> list[ItemOrValue]:
    async def _feed():
        for item in items:
            await async_sleep(interval)
            yield item

    stream = await async_send(_feed(), others=[name])
    return list(stream)


async def _gather_paced_pubsub(
    name: str, items: list[Item], interval: float, max_wait: float
) -> tuple[list[Item], list[ItemOrValue]]:
    receiver = AsyncPipe("receive", conf={"name": name, "max_wait": max_wait})
    received: list[Item] = []
    sent: list[ItemOrValue] = []

    async def _collect_receiver() -> None:
        nonlocal received
        received = [item async for item in receiver]

    async def _collect_sender() -> None:
        nonlocal sent
        sent = await _paced_publish(name, items, interval)

    async with create_task_group() as tg:
        tg.start_soon(_collect_receiver)
        tg.start_soon(_collect_sender)

    return received, sent


async def _stalled_after_first_item(name: str, max_wait: float) -> None:
    receiver = AsyncPipe("receive", conf={"name": name, "max_wait": max_wait})

    async def _stall_publisher() -> None:
        await async_hub.publish([name], {"x": 0}, timeout=1)
        await async_sleep(max_wait * 4)

    async with create_task_group() as tg:
        tg.start_soon(_stall_publisher)

        with pytest.raises(ReceiveTimeoutError, match=name) as exc_info:
            _ = [item async for item in receiver]

        assert exc_info.value.name == name
        assert not async_hub._slots
        tg.cancel_scope.cancel()


_ENGINES = [
    pytest.param(SyncPipe, id="sync"),
    pytest.param(AsyncPipe, id="async", marks=skipif_issync),
]

SRC = [{"content": "a"}, {"content": "b"}, {"content": "c"}]


def _aresolve[T](awaitable: Awaitable[Any], extract: Callable[..., T]) -> T:
    """Await *awaitable* on the async engine and return ``extract`` of the result."""

    async def _collect() -> T:
        return extract(await awaitable)

    return run(_collect)


def _run_on[T](
    pipe: type[SyncPipe] | type[AsyncPipe],
    build: PipeBuilder,
    extract: Callable[..., T],
) -> T:
    """
    Build a pipeline on *pipe*, resolve it, and return ``extract`` applied to
    the result. ``build(pipe)`` yields the terminal chain object; on the async
    engine that object is awaited before ``extract`` runs, so a single spec drives
    both engines.
    """
    if pipe is SyncPipe:
        result = extract(build(pipe))
    else:
        result = _aresolve(build(cast(type[AsyncPipe], pipe)), extract)

    return result


def _first_two[T](splits: Iterable[Iterator[T]]) -> tuple[T, T]:
    stream1, stream2 = splits
    return next(stream1), next(stream2)


class _CollectionTest:
    def setup_method(self):
        self.runs = 0

    def udf(self, item: Item) -> Item:
        self.runs += 1
        return item


class _Mod(ModuleName):
    HASH = "hash"
    TRUNCATE = "truncate"


class TestSyncCollections(_CollectionTest):
    def test_pipes_use_loopability_for_mapping(self):
        source = [{"content": "one"}, {"content": "two"}]
        transformer = SyncPipe("strtransform", source=source)
        input_pipe = SyncPipe("input", source=source)

        assert transformer.loopable
        assert transformer.mapify
        assert not input_pipe.loopable
        assert not input_pipe.mapify

    def test_pubsub(self, caplog):
        names = ["receiver1", "receiver2"]
        receiver1, receiver2 = [
            SyncPipe("receive", conf={"name": name, **recv_conf}) for name in names
        ]

        assert next(receiver1) == {"state": StreamState.PENDING}

        sender = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .udf(func=self.udf)
            .send(others=names)
        )

        assert next(sender) == {"content": "once is 1x"}
        assert next(sender) == {"content": "twice is 2x"}
        err_msg = (
            "Attempted to send {'content': 'once is 1x'} to non-existent 'receiver2'"
        )
        assert caplog.records[0].message == err_msg

        assert self.runs == 2
        assert next(receiver1) == {"state": StreamState.PENDING}
        assert next(receiver1) == {"content": "once is 1x"}
        assert next(receiver2) == {"state": StreamState.PENDING}

        assert next(sender) == {"content": "thrice is 3x"}
        assert next(receiver1) == {"content": "twice is 2x"}
        assert next(receiver2) == {"state": StreamState.PENDING}

        with pytest.raises(StopIteration):
            next(sender)

        assert next(receiver1) == {"content": "thrice is 3x"}

        with pytest.raises(StopIteration):
            next(receiver1)

        assert list(sender) == []

    def test_pubsub_funcs(self, capsys):
        receiver = SyncPipe("receive", conf={"name": "receiver", **recv_conf})
        changer = SyncPipe("receive", conf={"name": "changer", **recv_conf}, func=len)
        printer = SyncPipe("receive", conf={"name": "printer", **recv_conf}, func=print)
        assert next(receiver) == {"state": StreamState.PENDING}
        assert next(printer) == {"state": StreamState.PENDING}
        assert next(changer) == {"state": StreamState.PENDING}

        sender = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["receiver", "changer", "printer"])
        )

        assert next(sender) == {"content": "once is 1x"}
        assert next(receiver) == {"state": StreamState.PENDING}
        assert next(receiver) == {"content": "once is 1x"}
        assert next(changer) == {"state": StreamState.PENDING}
        assert next(changer) == 1
        assert next(printer) == {"state": StreamState.PENDING}
        assert next(printer) is None

        captured = capsys.readouterr()
        assert captured.out.split("\n")[0] == "{'content': 'once is 1x'}"

    @pytest.mark.xfail(
        reason="stripping lifecycle markers from the receiver stream is not yet "
        "implemented",
        strict=True,
    )
    def test_lifecycle_markers_do_not_leak_into_user_data(self):
        """
        A drained subscription must yield only user items, never ``StreamState``
        bookkeeping. Today ``receive`` surfaces ``{"state": StreamState.PENDING}``
        (and ``DONE`` on close) into the public stream, so the received values
        are not exactly the sent items.
        """
        receiver = SyncPipe("receive", conf={"name": "leakcheck", **recv_conf})
        drained = [next(receiver)]

        sender = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["leakcheck"])
        )

        list(sender)
        drained.extend(receiver)
        assert not any(map(is_stateful_item, drained))

    def test_send_signals_done_on_early_close(self):
        """
        A sender abandoned before it exhausts still signals DONE to the
        receiver it bound to, so the receiver terminates promptly rather than
        blocking until its ``max_wait`` elapses.

        The receiver uses a 30s ``max_wait``; terminating within a handful of
        polls proves it stopped because of the DONE delivered on close, not a
        timeout (which would need ~30000 polls).
        """
        conf = ReceiveConf({"name": "r", "wait": 0.001, "max_wait": 30})
        receiver = SyncPipe("receive", conf=conf)
        assert next(receiver) == {"state": StreamState.PENDING}

        sender = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["r"])
        )
        assert next(sender) == {"content": "once is 1x"}

        sender.close()
        drained = []

        for _ in range(100):
            try:
                drained.append(next(receiver))
            except StopIteration:
                break
        else:
            pytest.fail("receiver never terminated; DONE was not delivered on close")

        assert {"content": "once is 1x"} in drained

    def test_send_done_respects_channel_identity(self):
        """
        A sender's DONE is addressed to the exact receiver instance it bound
        to (by minted token), not merely to the channel name.

        The sender binds to two receivers. ``keep`` is left in place; ``r`` is
        replaced by a new receiver under the same name (a fresh token) before
        the sender is abandoned. Closing the sender delivers DONE to ``keep``
        (identity matches) but not to the replacement of ``r`` (stale token).
        The ``keep`` assertion is a positive control: it fails unless the close
        actually fired, so the identity assertion cannot pass vacuously.
        """
        r_conf = ReceiveConf({"name": "r", "wait": 0.001, "max_wait": 30})
        keep_conf = ReceiveConf({"name": "keep", "wait": 0.001, "max_wait": 30})
        first = SyncPipe("receive", conf=r_conf)
        keep = SyncPipe("receive", conf=keep_conf)
        next(first)
        next(keep)

        sender = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["r", "keep"])
        )
        assert next(sender) == {"content": "once is 1x"}

        sync_hub.close("r")
        second = SyncPipe("receive", conf=r_conf)
        next(second)
        sender.close()
        keep_q = list(sync_hub.queues.get("keep") or [])
        r_q = list(sync_hub.queues.get("r") or [])
        assert any(state is StreamState.DONE for state, _ in keep_q)
        assert all(state is not StreamState.DONE for state, _ in r_q)

    def test_subscribe_registers_without_priming(self):
        """
        ``subscribe`` registers the channel on construction, so a sender may
        publish before the receiver is ever iterated. The low-level
        ``SyncPipe("receive", ...)`` path still registers on first ``next()``.
        """
        subscribed = SyncPipe.subscribe("eager")
        raw = SyncPipe("receive", conf={"name": "lazy", **recv_conf})

        assert "eager" in sync_hub.receivers
        assert subscribed.state is PipeState.NEW
        assert "lazy" not in sync_hub.receivers

        # priming the raw pipe both registers it and surfaces a state marker
        assert next(raw) == {"state": StreamState.PENDING}
        assert "lazy" in sync_hub.receivers

    def test_subscribe_idle_drain_is_non_blocking(self):
        """
        Draining a receiver whose sender has not run yields nothing straight
        away rather than polling until ``max_wait``.

        The sync backend has no producer/consumer concurrency — ``send`` pushes
        only when the sender pipe is advanced, on this same thread — so a
        blocking wait here could never be satisfied by anyone. Timing is the
        assertion because a blocking drain still *returns* ``[]``; only the
        elapsed time distinguishes the two.
        """
        started = perf_counter()
        assert list(SyncPipe.subscribe("idle")) == []
        assert perf_counter() - started < 0.5

    def test_publish_requires_a_channel_name(self):
        """``others`` is an operand, so an empty one is a call-site error."""
        with pytest.raises(TypeError, match="requires the 'others' keyword"):
            list(SyncPipe.publish([{"title": "orphan"}]))

    @pytest.mark.xfail(
        reason="Idle drain ending the pass is not yet implemented", strict=True
    )
    def test_idle_drain_ends_the_pass_not_the_subscription(self):
        """
        Draining a receiver before its sender runs must leave the channel
        registered, so a later publish still lands and a fresh drain sees it.

        Today ``receive.parser`` calls ``close(name)`` on idle expiry as well as
        on DONE, and ``SyncPubSubHub.close`` drops the receiver, queue, and id
        together. So the subscription dies with the first empty pass and the
        sender's bound id goes stale.
        """
        items = [{"title": "late"}]
        assert list(SyncPipe.subscribe("survivor")) == []
        assert "survivor" in sync_hub.receivers

        _ = list(SyncPipe.publish(items, "survivor"))
        assert list(SyncPipe.subscribe("survivor")) == items

    @pytest.mark.smoke
    def test_stream(self):
        """Tests a basic stream pipeline."""
        stream = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .strreplace(conf=strr_conf, assign="content")
            .slugify(assign="content")
            .hash(assign="content")
            .udf(func=self.udf)
        )

        first_item = next(stream)
        assert first_item == {"content": 396558121}
        assert self.runs == 1

    @pytest.mark.slow
    @pytest.mark.timeout(30)
    def test_pstream(self):
        """Tests a parallel stream pipeline."""
        stream = (
            SyncPipe("itembuilder", conf=builder_conf, parallel=True)
            .tokenizer(emit=True)
            .strreplace(conf=strr_conf, assign="content")
            .slugify(assign="content")
            .hash(assign="content")
            .udf(func=self.udf)
        )

        expected = (
            SyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .strreplace(conf=strr_conf, assign="content")
            .slugify(assign="content")
            .hash(assign="content")
        )
        result = list(stream)
        actual_content = sorted(cast(dict, item)["content"] for item in result)
        expected_content = sorted(cast(dict, item)["content"] for item in expected)
        assert actual_content == expected_content
        assert self.runs == 3


@pytest.mark.slow
class TestSyncPipeExecutor:
    def test_process_executor_creates_pool(self):
        with SyncPipe("hash", source=SRC, parallel=True, threads=False) as pipe:
            assert pipe.executor is Executor.PROCESS
            assert pipe.pool is not None
            assert len(list(pipe)) == 3

    def test_thread_executor_creates_pool(self):
        with SyncPipe("hash", source=SRC, parallel=True) as pipe:
            assert pipe.executor is Executor.THREAD
            assert pipe.pool is not None
            assert len(list(pipe)) == 3

    def test_inline_skips_pool_and_runs_sequentially(self):
        pipe = SyncPipe("hash", source=SRC)
        assert pipe.executor is Executor.INLINE
        assert not pipe.parallelize
        assert pipe.pool is None
        assert len(list(pipe)) == 3

    def test_executor_propagates_through_chain(self):
        head = SyncPipe("itembuilder", conf={"attrs": {"key": "content", "value": "a"}})
        assert head.hash().executor is Executor.INLINE


@skipif_issync
class TestAsyncCollections(_CollectionTest):
    def test_pipes_use_loopability_for_mapping(self):
        async_transformer = AsyncPipe("strtransform")
        async_input_pipe = AsyncPipe("input")

        assert async_transformer.loopable
        assert async_transformer.mapify
        assert not async_input_pipe.loopable
        assert not async_input_pipe.mapify

    def test_stream(self, capsys):
        """Tests a asynchronous stream pipeline."""

        async def main():
            stream = await (
                AsyncPipe("itembuilder", conf=builder_conf)
                .tokenizer(emit=True)
                .udf(func=self.udf)
                .strreplace(conf=strr_conf, assign="content")
                .udf(func=self.udf)
                .slugify(assign="content")
                .udf(func=self.udf)
                .hash(assign="content")
            )

            print(next(stream))

        run(main)

        captured = capsys.readouterr()
        assert self.runs == 9
        assert captured.out == "{'content': 396558121}\n"

    @pytest.mark.timeout(10)
    def test_pubsub(self):
        """
        Two concurrent async receivers each collect every item a sender pushes,
        and the sender's own output is unchanged (passthrough).

        Each receiver has its own AnyIO rendezvous channel; publish and subscribe
        converge on the same named slot, so startup needs no delay and completion
        is channel closure (nothing coordinates startup or DONE by hand). If
        completion regressed the receivers would block forever, so the timeout
        marker makes that a failure rather than a hang. Delivery is materialized
        (P7.2): each receiver returns its whole batch once the sender completes.
        """
        names = ["receiver1", "receiver2"]
        receivers = [
            AsyncPipe("receive", conf={"name": name, **recv_conf}) for name in names
        ]
        sender = (
            AsyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .udf(func=self.udf)
            .send(others=["receiver1", "receiver2"])
        )

        expected = [
            {"content": "once is 1x"},
            {"content": "twice is 2x"},
            {"content": "thrice is 3x"},
        ]

        for result in run(_gather_pubsub, sender, *receivers):
            assert result == expected

        assert self.runs == 3

        # After a normal run no channel slot lingers in the async hub
        assert not async_hub._slots

    def test_pubsub_funcs(self, capsys):
        receiver = AsyncPipe("receive", conf={"name": "receiver", **recv_conf})
        changer = AsyncPipe("receive", conf={"name": "changer", **recv_conf}, func=len)
        printer = AsyncPipe(
            "receive", conf={"name": "printer", **recv_conf}, func=print
        )

        sender = (
            AsyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["receiver", "changer", "printer"])
        )

        expected_receiver = [
            {"content": "once is 1x"},
            {"content": "twice is 2x"},
            {"content": "thrice is 3x"},
        ]

        expected_changer = [1, 1, 1]
        expected_printer = [None, None, None]

        results = run(_gather_pubsub, sender, receiver, changer, printer)
        assert results[0] == expected_receiver
        assert results[3] == expected_receiver
        assert results[1] == expected_changer
        assert results[2] == expected_printer

        captured = capsys.readouterr()
        assert captured.out.split("\n")[0] == "{'content': 'once is 1x'}"

    @pytest.mark.timeout(10)
    def test_pubsub_missing_receiver_times_out(self):
        """
        A publish to a name that is never subscribed fails fast, bounded by
        ``max_wait``, rather than dropping data or hanging.
        """
        sender = (
            AsyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["ghost"], conf={"max_wait": 0.05})
        )

        with pytest.raises(ReceiverUnavailableError):
            run(_drain_ghost, sender)

    @pytest.mark.timeout(10)
    def test_pubsub_missing_sender_times_out(self):
        """
        A receiver subscribed to a name that never gets a publisher fails fast
        within ``max_wait`` with a typed diagnostic naming the receiver, and
        cleans up its hub slot so a later run can reuse the channel name.
        """
        receiver = AsyncPipe("receive", conf={"name": "reciever", "max_wait": 0.05})
        started = perf_counter()

        with pytest.raises(ReceiveTimeoutError, match="reciever") as exc_info:
            run(_drain_ghost, receiver)

        elapsed = perf_counter() - started
        assert elapsed < 1.0
        assert isinstance(exc_info.value, PubSubError)
        assert exc_info.value.name == "reciever"
        assert receiver.state is PipeState.FAILED
        assert not async_hub._slots

        fresh_receiver = AsyncPipe("receive", conf={"name": "reciever", **recv_conf})
        sender = (
            AsyncPipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .send(others=["reciever"])
        )
        results = run(_gather_pubsub, sender, fresh_receiver)
        assert list(results[0]) == [
            {"content": "once is 1x"},
            {"content": "twice is 2x"},
            {"content": "thrice is 3x"},
        ]
        assert not async_hub._slots

    @pytest.mark.timeout(10)
    def test_pubsub_receive_resets_idle_timeout(self):
        """
        ``max_wait`` is an idle timeout rather than a total subscription
        lifetime: each received item resets the window, and normal sender
        completion closes the channel cleanly without raising.
        """
        items: list[Item] = [{"x": i} for i in range(4)]
        received, sent = run(_gather_paced_pubsub, "paced", items, 0.04, 0.1)

        assert received == items
        assert sent == items
        assert not async_hub._slots

    @pytest.mark.timeout(10)
    def test_pubsub_stalled_sender_times_out_after_item(self):
        """
        After an item resets the idle window, a subsequent silence longer than
        ``max_wait`` without channel closure still raises ``ReceiveTimeoutError``
        and discards the hub slot.
        """
        run(_stalled_after_first_item, "stalled", 0.05)
        assert not async_hub._slots

    def test_pstream(self):
        """Tests a parallel asynchronous stream pipeline."""
        result = {}

        async def main():
            stream = await (
                AsyncPipe("itembuilder", conf=builder_conf, parallel=True)
                .tokenizer(emit=True)
                .strreplace(conf=strr_conf, assign="content")
                .slugify(assign="content")
                .hash(assign="content")
                .udf(func=self.udf)
            )
            result["first"] = next(stream)

        run(main)
        assert result["first"] == {"content": 396558121}
        assert self.runs == 3


class TestCollectionParity(_CollectionTest):
    """Behaviors whose observable output is identical across both engines."""

    @pytest.mark.parametrize("pipe", _ENGINES)
    def test_udf(self, pipe):
        build = lambda pipe: (
            pipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .udf(func=itemgetter("content"))
        )
        assert _run_on(pipe, build, next) == "once is 1x"

    @pytest.mark.parametrize("pipe", _ENGINES)
    def test_export(self, pipe):
        build = lambda pipe: (
            pipe("itembuilder", conf=builder_conf).tokenizer(emit=True).export()
        )
        assert _run_on(pipe, build, noop) == [
            {"content": "once is 1x"},
            {"content": "twice is 2x"},
            {"content": "thrice is 3x"},
        ]

    @pytest.mark.parametrize("pipe", _ENGINES)
    def test_split(self, pipe):
        build = lambda pipe: (
            pipe("itembuilder", conf=builder_conf)
            .tokenizer(emit=True)
            .udf(func=self.udf)
            .split()
        )
        first1, first2 = _run_on(pipe, build, _first_two)
        assert first1 == {"content": "once is 1x"}
        assert first2 == {"content": "once is 1x"}
        assert self.runs == 3


@skipif_issync
class TestReceiveIdleTimeoutParity:
    """Sync and async receivers share ``max_wait`` idle-timeout semantics."""

    @pytest.mark.timeout(10)
    def test_active_stream_exceeding_max_wait_completes_in_both_modes(self):
        items: list[Item] = [{"x": i} for i in range(4)]

        def _paced_sync_source() -> Iterator[Item]:
            for item in items:
                sleep(0.04)
                yield item

        sync_started = perf_counter()
        sync_receiver = SyncPipe(
            "receive", conf={"name": "parity", "wait": 0.01, "max_wait": 0.1}
        )
        assert next(sync_receiver) == {"state": StreamState.PENDING}

        sync_sender = SyncPipe("send", source=_paced_sync_source(), others=["parity"])

        with ThreadPool(1) as pool:
            sender_job = pool.apply_async(list, (sync_sender,))
            sync_items = [x for x in sync_receiver if not is_stateful_item(x)]
            sync_sent = sender_job.get(timeout=5)

        sync_elapsed = perf_counter() - sync_started

        async_started = perf_counter()
        async_items, async_sent = run(_gather_paced_pubsub, "parity", items, 0.04, 0.1)
        async_elapsed = perf_counter() - async_started

        assert sync_items == async_items == items
        assert sync_sent == async_sent == items
        assert sync_elapsed > 0.1
        assert async_elapsed > 0.1
        assert "parity" not in sync_hub.receivers
        assert "parity" not in sync_hub.queues
        assert not async_hub._slots

    @pytest.mark.timeout(10)
    def test_unfed_receiver_terminates_within_max_wait_in_both_modes(self):
        sync_started = perf_counter()
        sync_receiver = SyncPipe(
            "receive", conf={"name": "unfed", "wait": 0.01, "max_wait": 0.03}
        )
        sync_items = [x for x in sync_receiver if not is_stateful_item(x)]
        sync_elapsed = perf_counter() - sync_started

        async_started = perf_counter()
        async_receiver = AsyncPipe("receive", conf={"name": "unfed", "max_wait": 0.03})

        with pytest.raises(ReceiveTimeoutError, match="unfed"):
            run(_drain_ghost, async_receiver)

        async_elapsed = perf_counter() - async_started

        assert sync_items == []
        assert sync_elapsed < 1.0
        assert async_elapsed < 1.0
        assert "unfed" not in sync_hub.receivers
        assert "unfed" not in sync_hub.queues
        assert "unfed" not in sync_hub.ids
        assert not async_hub._slots


class TestPoolLifecycle:
    """Owned pools are cleaned up; caller-provided pools remain usable."""

    def _parallel_pipe(self) -> SyncPipe:
        source = [{"content": "a"}, {"content": "b"}]
        return SyncPipe("hash", source=source, parallel=True)

    def test_enter_returns_self(self):
        pipe = self._parallel_pipe()

        with pipe as flow:
            assert flow is pipe

    def test_owned_pool_closed_on_exit(self):
        pipe = self._parallel_pipe()

        assert pipe._pool_handle is not None
        assert pipe._pool_handle.owned
        assert pipe.pool is not None

        with pipe:
            assert len(list(pipe)) == 2
            assert pipe.pool is not None

        assert pipe.pool is None
        assert pipe._pool_handle.owned

    def test_owned_pool_terminated_on_exception(self):
        pipe = self._parallel_pipe()

        assert pipe._pool_handle is not None
        assert pipe._pool_handle.owned
        assert pipe.pool is not None

        with pytest.raises(RuntimeError), pipe:
            raise RuntimeError("boom")

        assert pipe.pool is None
        assert pipe._pool_handle.owned

    def test_borrowed_pool_not_closed(self):
        pool = ThreadPool(2)

        try:
            source = [{"content": "a"}]
            pipe = SyncPipe("hash", source=source, parallel=True, pool=pool)

            assert pipe._pool_handle is not None
            assert not pipe._pool_handle.owned
            assert pipe.pool is pool

            with pipe:
                assert len(list(pipe)) == 1

            assert pipe.pool is pool
            assert pool.map(lambda x: x, [1, 2]) == [1, 2]
        finally:
            pool.close()
            pool.join()

    def test_close_is_idempotent(self):
        pipe = self._parallel_pipe()
        pipe.close()
        pipe.close()
        assert pipe.pool is None

    def test_collection_owned_pool_closed_on_exit(self):
        coll = SyncCollection([{"url": get_path("feed.xml")}], parallel=True)

        assert coll._pool_handle is not None
        assert coll._pool_handle.owned
        assert coll.pool is not None

        with coll:
            assert list(coll)
            assert coll.pool is not None

        assert coll.pool is None
        assert coll._pool_handle.owned


class TestSyncPipeChaining:
    """positional ``.pipe(name)`` and the ``|`` operators."""

    def test_pipe_accepts_positional_name(self):
        flow = SyncPipe("hash", source=SRC)
        chained = flow.pipe("hash")
        assert chained.name == "hash"
        assert chained.source is flow
        assert len(list(chained)) == 3

    def test_pipe_method_matches_operator(self):
        flow = SyncPipe("hash", source=SRC)
        chained = flow.pipe("truncate", conf={"count": 1})
        assert chained.name == "truncate"
        assert chained.conf == {"count": 1}
        assert len(list(chained)) == 1

    def test_or_string_matches_attribute_chaining(self):
        via_or = list(SyncPipe("hash", source=SRC) | "hash")
        via_attr = list(SyncPipe("hash", source=SRC).hash())
        assert via_or == via_attr
        assert len(via_or) == 3

    def test_or_string_sets_source_to_lhs(self):
        flow = SyncPipe("hash", source=SRC)
        piped = flow | "hash"
        assert piped.name == "hash"
        assert piped.source is flow

    def test_or_tuple_applies_conf(self):
        piped = SyncPipe("hash", source=SRC) | ("truncate", {"count": 1})
        assert piped.name == "truncate"
        assert piped.conf == {"count": 1}
        assert len(list(piped)) == 1

    def test_or_template_rebinds_onto_lhs(self):
        flow = SyncPipe("hash", source=SRC)
        piped = flow | SyncPipe("truncate", conf={"count": 1})
        assert piped.name == "truncate"
        assert piped.conf == {"count": 1}
        assert piped.source is flow
        assert len(list(piped)) == 1

    def test_ror_seeds_source_from_stream(self):
        primed = SRC | SyncPipe("hash")
        assert primed.name == "hash"
        assert list(primed.source) == SRC
        assert len(list(primed)) == 3

    def test_ror_preserves_definitional_kwargs(self):
        primed = SRC | SyncPipe("tokenizer", conf={"delimiter": " "}, emit=False)
        assert primed.name == "tokenizer"
        assert not primed.kwargs["emit"]

    def test_or_unsupported_rhs_raises_type_error(self):
        with pytest.raises(TypeError):
            _ = SyncPipe("hash", source=SRC) | 5

    def test_ror_rejects_non_template_target(self):
        # a source-bound pipe is not a rebind target
        with pytest.raises(TypeError):
            _ = SRC | SyncPipe("hash", source=SRC)


@skipif_issync
class TestAsyncPipeChaining:
    """The ``|`` operators wire AsyncPipe pipes (construction is loop-free)."""

    def test_async_pipe_accepts_positional_name(self):
        flow = AsyncPipe("hash", source=SRC)
        chained = flow.async_pipe("hash")
        assert chained.name == "hash"
        assert chained.source is flow

    def test_or_string_and_tuple(self):
        flow = AsyncPipe("hash", source=SRC)
        assert (flow | "hash").name == "hash"
        spec = AsyncPipe("hash", source=SRC) | ("truncate", {"count": 1})
        assert spec.name == "truncate"
        assert spec.conf == {"count": 1}

    def test_or_template_rebinds_onto_lhs(self):
        flow = AsyncPipe("hash", source=SRC)
        piped = flow | AsyncPipe("truncate", conf={"count": 1})
        assert piped.name == "truncate"
        assert piped.conf == {"count": 1}
        assert piped.source is flow

    def test_ror_seeds_source_from_stream(self):
        primed = SRC | AsyncPipe("hash")
        assert primed.name == "hash"
        assert primed.source is not None

    def test_or_unsupported_rhs_raises_type_error(self):
        with pytest.raises(TypeError):
            _ = AsyncPipe("hash", source=SRC) | 5


class TestModuleNameEnum:
    """A ``ModuleName`` enum is accepted anywhere a name string is."""

    def test_normalize_module_name(self):
        assert normalize_module_name(_Mod.HASH) == "hash"
        assert normalize_module_name("hash") == "hash"
        assert normalize_module_name(None) == ""

    def test_constructor_stores_plain_string(self):
        pipe = SyncPipe(_Mod.HASH, source=SRC)
        assert pipe.name == "hash"
        assert type(pipe.name) is str
        assert len(list(pipe)) == 3

    def test_enum_and_string_resolve_identically(self):
        via_enum = list(SyncPipe(_Mod.HASH, source=SRC))
        via_str = list(SyncPipe("hash", source=SRC))
        assert via_enum == via_str

    def test_enum_through_operator_and_method(self):
        via_or = SyncPipe(_Mod.HASH, source=SRC) | _Mod.TRUNCATE
        via_method = SyncPipe(_Mod.HASH, source=SRC).pipe(
            _Mod.TRUNCATE, conf={"count": 1}
        )
        assert via_or.name == "truncate"
        assert via_method.name == "truncate"
        assert len(list(via_method)) == 1


class TestExportTargets:
    """``Targets`` members mirror the ``export`` converter registry."""

    def test_member_and_string_export_identically(self):
        items = [{"a": 1}]
        assert (
            export(items, Targets.JSON).getvalue() == export(items, "json").getvalue()
        )

    def test_every_converter_has_a_member(self):
        assert set(CONVERSION_FUNCS) <= set(Targets)
