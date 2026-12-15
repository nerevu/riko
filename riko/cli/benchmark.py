"""Benchmark command for timing sync, async, and parallel pipe execution."""

from __future__ import annotations

import typing
from functools import partial
from itertools import chain
from multiprocessing import Pool
from multiprocessing.dummy import Pool as ThreadPool
from time import sleep, time
from timeit import repeat
from typing import TYPE_CHECKING

from riko.bado._backend import async_sleep, is_async
from riko.bado._backend import run as async_run
from riko.bado._concurrent import async_map
from riko.bado.itertools import alist
from riko.base._config import get_worker_cnt, settings
from riko.base._paths import get_path
from riko.definitions._workflow_definition import Workflow
from riko.modules.fetch import async_pipe as async_fetch
from riko.modules.fetch import pipe as fetch
from riko.modules.regex import pipe as regex
from riko.runtime._pipeline import Pipeline
from riko.types._workflow import OUT
from riko.types.modules import FetchConf, RegexRawConf, RegexRawRule

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from riko.types._streams import Item, Items
    from riko.types._workflow import RawEdge, RawNode, RawWorkflow
    from riko.types._wrappers import (
        AsyncFunc,
        ParserMaterializedOutput,
        SyncProcessorWrapperOutput,
    )

type AsyncTest = AsyncFunc[object]

NUMBER = 1
LOOPS = 1
DELAY = settings.benchmark_delay
WORKER_CNT = settings.benchmark_worker_cnt
UNION_ID = "union-1"

REGEX_RULE = RegexRawRule(
    {
        "field": {"type": "text", "value": "title"},
        "match": {"type": "text", "value": "a"},
        "replace": {"type": "text", "value": "b"},
    }
)

REGEX_CONF = RegexRawConf({"rule": [REGEX_RULE]})

files: list[str] = [
    "ouseful.xml",
    "feed.xml",
    "delicious.xml",
    "psychemedia_delicious.xml",
    "ouseful_feedburner.xml",
    "TheEdTechie.xml",
    "yodel.xml",
    "gawker.xml",
    "health.xml",
    "topstories.xml",
    "autoblog.xml",
    "fourtitude.xml",
    "greenhughes.xml",
    "psychemedia_slideshare.xml",
]

urls: list[str] = [get_path(f) for f in files]
confs: list[FetchConf] = [FetchConf({"url": url}) for url in urls]
length: int = len(files)
pool_length: int = min(length, WORKER_CNT) if WORKER_CNT else length
iterable: list[float] = [DELAY for _ in files]

items: list[Item] = [{"title": f"a{i}"} for i in range(200)]


def build_fanin() -> Workflow:
    """Builds one workflow fanning a fetch of every feed into a single union."""
    nodes: list[RawNode] = [
        {"id": f"fetch-{pos}", "name": "fetch", "conf": conf}
        for pos, conf in enumerate(confs)
    ]
    edges: list[RawEdge] = [
        {
            "source": {"node_id": f"fetch-{pos}", "port": OUT},
            "target": {"node_id": UNION_ID, "port": "in" if pos == 0 else f"in:{pos}"},
        }
        for pos in range(length)
    ]
    nodes.append({"id": UNION_ID, "name": "union"})
    raw: RawWorkflow = {
        "nodes": nodes,
        "edges": edges,
        "outputs": {"default": {"node_id": UNION_ID, "port": OUT}},
    }
    return Workflow.from_raw(raw)


fanin: Workflow = build_fanin()


def get_chunksize(length: int, worker_cnt: int) -> int:
    """
    Computes items per worker task, targeting four batches per worker.

    Args:
        length: The number of items to spread across the pool.
        worker_cnt: The pool size.

    Returns:
        The batch size, never less than one.

    Examples:
        >>> get_chunksize(80, 4), get_chunksize(3, 4)
        (5, 1)

    """
    return (length // (worker_cnt * 4)) or 1


def baseline_sync() -> list[None]:
    """Sleeps once per feed in turn."""
    return list(map(sleep, iterable))


def baseline_threads() -> list[None]:
    """Sleeps once per feed across a thread pool."""
    worker_cnt = get_worker_cnt(pool_length)
    chunksize = get_chunksize(length, worker_cnt)

    with ThreadPool(worker_cnt) as pool:
        result = list(pool.imap_unordered(sleep, iterable, chunksize=chunksize))

    return result


def baseline_procs() -> list[None]:
    """Sleeps once per feed across a process pool."""
    worker_cnt = get_worker_cnt(pool_length, threads=False)
    chunksize = get_chunksize(length, worker_cnt)

    with Pool(worker_cnt) as pool:
        result = list(pool.imap_unordered(sleep, iterable, chunksize=chunksize))

    return result


def sync_module() -> ParserMaterializedOutput:
    """Fetches every feed by calling the ``fetch`` module directly."""
    pipes = (fetch(conf=conf) for conf in confs)
    return list(chain.from_iterable(pipes))


def sync_module_per_item() -> Items:
    """Calls a cheap module once per item, so every call prepares afresh."""
    pipes = (regex([item], conf=REGEX_CONF) for item in items)
    return list(chain.from_iterable(pipes))


def sync_prepared_per_item() -> Items:
    """Prepares the same module once, then calls the prepared result once per item."""
    call = regex.prepare(conf=REGEX_CONF)
    results = (call([item]) for item in items)
    outputs = typing.cast("Iterable[SyncProcessorWrapperOutput]", results)  # noqa: TID251
    return list(chain.from_iterable(outputs))


def sync_pipeline() -> Items:
    """Fetches every feed through its own one-module ``Pipeline``."""
    results: list[Item] = []

    for conf in confs:
        results.extend(Pipeline.from_module("fetch", conf=conf))

    return results


def sync_workflow() -> Items:
    """Fetches every feed through one ``Pipeline`` fanning into a union."""
    return list(Pipeline(fanin))


async def baseline_async() -> list[None]:
    """Sleeps once per feed concurrently, the async floor."""
    return await async_map(async_sleep, iterable)


async def _delayed_fetch(conf: FetchConf) -> SyncProcessorWrapperOutput:
    """Sleeps for the benchmark delay, then fetches one feed asynchronously."""
    await async_sleep(DELAY)
    return await async_fetch({}, conf)


async def async_module() -> list[SyncProcessorWrapperOutput]:
    """Fetches each feed concurrently after the benchmark delay."""
    return await async_map(_delayed_fetch, confs)


async def async_pipeline() -> Items:
    """Asynchronously fetches every feed through its own one-module ``Pipeline``."""
    results: list[Item] = []

    for conf in confs:
        pipeline = Pipeline.from_module("fetch", conf=conf)
        results.extend(await alist(pipeline))

    return results


async def async_workflow() -> Items:
    """Fetches every feed asynchronously through one fan-in ``Pipeline``."""
    return await alist(Pipeline(fanin))


def _summarize_results(results: Sequence[float]) -> tuple[float, str]:
    """Scales the best of the timings to the largest unit it fills."""
    switch = {0: "secs", 3: "msecs", 6: "usecs"}
    best = min(results)

    for places in [0, 3, 6]:
        factor = pow(10, places)
        if 1 / best < factor:
            break

    return round(best * factor, 2), switch[places]


def _print_time(test: str, max_chars: int, run_time: float, units: str) -> None:
    """Prints one benchmark's best time beside its right-aligned label."""
    padded = test.zfill(max_chars).replace("0", " ")
    msg = "{0} - {1} repetitions/loop, best of {2} loops: {3} {4}"
    print(msg.format(padded, NUMBER, LOOPS, run_time, units))


async def _run_async(tests: Sequence[AsyncTest], max_chars: int) -> None:
    """Times each async benchmark and prints its best loop."""
    for test in tests:
        results = []

        for _ in range(LOOPS):
            loop = 0

            for _ in range(NUMBER):
                start = time()
                await test()
                loop += time() - start

            results.append(loop)

        run_time, units = _summarize_results(results)
        _print_time(test.__name__, max_chars, run_time, units)


def main() -> None:
    """Times every supported benchmark and prints the results."""
    run = partial(repeat, repeat=LOOPS, number=NUMBER)
    sync_tests = [
        "baseline_sync",
        "baseline_threads",
        "baseline_procs",
        "sync_module",
        "sync_module_per_item",
        "sync_prepared_per_item",
        "sync_pipeline",
        "sync_workflow",
    ]

    if is_async:
        async_tests = [baseline_async, async_module, async_pipeline, async_workflow]
        combined_tests = sync_tests + [f.__name__ for f in async_tests]
    else:
        async_tests = []
        combined_tests = sync_tests

    max_chars = max(list(map(len, combined_tests)))

    for test in sync_tests:
        results = run(f"{test}()", setup=f"from riko.cli.benchmark import {test}")
        run_time, units = _summarize_results(results)
        _print_time(test, max_chars, run_time, units)

    if is_async:
        async_run(_run_async, async_tests, max_chars)


if __name__ == "__main__":
    main()
