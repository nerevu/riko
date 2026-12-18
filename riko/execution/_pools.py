# vim: sw=4:ts=4:expandtab
"""
Worker pool for per-item work in synchronous executions.

An execution spreads a mappable node's items across one shared thread or process pool.
A run that is never read starts none. A worker thread opens a node's per-item results,
in the consumer's context variables, and reads the first one. The consumer reads the
rest as it asks for them.

A worker process collects an item's whole output instead. A dead worker process fails
the run with ``BrokenProcessPool`` rather than leaving it waiting.
"""

from __future__ import annotations

from concurrent.futures import Executor, Future, ProcessPoolExecutor
from contextvars import copy_context
from math import inf
from typing import TYPE_CHECKING, override

from attrs import define, field

from riko.base._dateutils import Deadline
from riko.base._iterutils import gen_instances

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["WorkerPool"]


def _is_unsettled[R](future: Future[R]) -> bool:
    """Checks whether ``future`` is unfinished, cancelled, or failed."""
    return not future.done() or future.cancelled() or future.exception() is not None


@define(eq=False)
class WorkerPool(Executor):
    """
    Runs work on a worker pool and decides how the pool is released.

    Shutting down waits on the pool only when every submitted call finished successfully
    without being cancelled. Cancels read-ahead work and stops busy worker processes
    otherwise. Kills any still running ``timeout`` seconds after the first. An infinite
    ``timeout`` waits for them. Busy threads cannot be stopped, only waited on. A
    shutdown that doesn't wait returns at once and kills nothing.

    Args:
        pool: The worker pool.

    Keyword Args:
        timeout: Seconds stopped worker processes get to exit (default: inf).

    Examples:
        >>> from concurrent.futures import ThreadPoolExecutor
        >>>
        >>> with WorkerPool(ThreadPoolExecutor(2)) as pool:
        ...     pool.submit(abs, -1).result()
        1

    """

    pool: Executor
    timeout: float = field(default=inf, kw_only=True)
    _unsettled: set[object] = field(factory=set, init=False)
    _closed: bool = field(default=False, init=False)

    def _settle[R](self, future: Future[R]) -> None:
        """Forgets a future that finished without being cancelled or failing."""
        if not _is_unsettled(future):
            self._unsettled.discard(future)

    @override
    def submit[R, **P](
        self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[R]:
        """
        Schedules ``fn(*args, **kwargs)`` on the pool.

        A worker thread runs ``fn`` in a copy of the caller's ``contextvars`` context,
        like ``asyncio.to_thread``. A worker process starts from its own context.
        """
        if isinstance(self.pool, ProcessPoolExecutor):
            future = self.pool.submit(fn, *args, **kwargs)
        else:
            future = self.pool.submit(copy_context().run, fn, *args, **kwargs)

        self._unsettled.add(future)
        future.add_done_callback(self._settle)
        return future

    @override
    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """
        Releases the pool once by either letting its work finish or terminating it.

        Keyword Args:
            wait: Whether to block until the pool is released. When false, returns at
                once (default: True).

            cancel_futures: Whether to always terminate the pool. When false (the
                default), terminates only if a submitted call hasn't finished, was
                cancelled, or failed.

        """
        if not self._closed:
            self._closed = True
            futures = list(gen_instances(tuple(self._unsettled), Future))

            if cancel_futures or any(map(_is_unsettled, futures)):
                self.terminate(wait)
            else:
                self.close(wait)

    def close(self, wait: bool = True) -> None:
        """
        Releases the pool once its pending work finishes.

        Keyword Args:
            wait: Whether to block until the pending work finishes and the pool is
                released. When false, returns at once (default: True).

        """
        self.pool.shutdown(wait=wait)

    def terminate(self, wait: bool = True) -> None:
        """
        Cancels the pending work and stops the running workers.

        Keyword Args:
            wait: Whether to block until the running workers exit. Kills worker
                processes still running ``timeout`` seconds after the stop. When false,
                returns at once and kills nothing (default: True).

        """
        pool = self.pool
        isprocess = isinstance(pool, ProcessPoolExecutor)

        # concurrent.futures.ProcessPoolExecutor.terminate_workers (as of Python 3.14)
        # stops each worker once and then forgets it. Nothing is left to kill a worker
        # that outlives the deadline. Replace once it takes a timeout that ends in a
        # kill.
        processes = pool._processes if isprocess else None
        workers = [] if processes is None else list(processes.values())

        # `cancel_futures` drops only queued work. The loop below stops busy workers.
        pool.shutdown(wait=wait and not isprocess, cancel_futures=True)

        for worker in workers:
            worker.terminate()

        if wait:
            deadline = Deadline.from_timeout(self.timeout)

            for worker in workers:
                worker.join(deadline.remaining)

                if worker.is_alive():
                    worker.kill()
                    worker.join()
