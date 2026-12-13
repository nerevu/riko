# vim: sw=4:ts=4:expandtab
"""
Provides a fan-in whose branches read their sources ahead, up to a limit at once.

Each branch reads one source. Once any branch is read, a task of its own reads each
open branch's source one item ahead of the consumer, so a slow source does not hold
up the others. At most ``limit`` branches open ahead of the consumer, in port order.

"""

from __future__ import annotations

from typing import TYPE_CHECKING

from riko.base._config import DEF_CONCURRENCY_LIMIT, require_limit

from ._concurrent import HostedStream, send_each

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from riko.base._config import Limit

    from ._concurrent import StartSoon


class _FanIn[T]:
    """
    Holds the admission state that one fan-in's branches share.

    Args:
        start_soon: Starts each task that reads a branch's source ahead.
        limit: The number of branches that may be open ahead of the consumer.

    """

    def __init__(self, start_soon: StartSoon, limit: Limit) -> None:
        self.start_soon: StartSoon = start_soon
        self.limit: Limit = limit
        self.branches: tuple[FanInBranch[T], ...] = ()
        self.open: int = 0
        self.next: int = 0


class FanInBranch[T](HostedStream[T, T]):
    """
    Reads one source of a fan-in, which a task of its own reads one item ahead.

    A read failure raises from this branch's next read, never from its close.

    Args:
        source: The source the branch reads.
        state: The admission state the fan-in's branches share.

    """

    def __init__(self, source: AsyncIterator[T], state: _FanIn[T]) -> None:
        super().__init__(source, state.start_soon, send_each)
        self._state: _FanIn[T] = state

    def _admit(self) -> None:
        """Opens the unopened branches up to the limit and in port order."""
        state = self._state

        while state.open < state.limit and state.next < len(state.branches):
            branch = state.branches[state.next]
            state.next += 1

            if not branch._closed:
                branch._open()

    def _on_end(self, *, stopped: bool) -> None:
        """Frees the branch's place and, unless it was stopped, opens the next one."""
        self._state.open -= 1

        if not stopped:
            self._admit()

    def _on_start(self) -> None:
        """Takes a place for the branch."""
        self._state.open += 1

    async def __anext__(self) -> T:
        if self._results is None and not self._closed:
            self._admit()

        return await super().__anext__()


def build_fan_in[T](
    *sources: AsyncIterator[T],
    start_soon: StartSoon,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
) -> list[FanInBranch[T]]:
    """
    Builds one branch per source by reading the sources ahead in their own tasks.

    On the first branch read, opens ``limit`` unopened branches in port order. Then
    opens the read branch itself, even past ``limit``. A branch whose source ends or
    fails lets the next unopened one open. Closing a branch frees its place but opens no
    other.

    Args:
        sources: The sources to read, in port order.

    Keyword Args:
        start_soon: Starts each task that reads a branch's source ahead.

        limit: The number of branches that may be open ahead of the consumer (greater
            than 0, or ``math.inf``).

    Returns:
        The branches, in port order.

    Raises:
        TypeError: If ``limit`` is a bool, or neither an int nor ``math.inf``.
        ValueError: If ``limit`` is less than 1.

    Examples:
        >>> from riko import alist, run
        >>> from riko.bado import as_async
        >>> from riko.bado._backend import create_task_group
        >>>
        >>> async def main():
        ...     sources = as_async("ab"), as_async("c")
        ...
        ...     async with create_task_group() as tg:
        ...         first, second = build_fan_in(*sources, start_soon=tg.start_soon)
        ...         return await alist(first), await alist(second)
        >>>
        >>> run(main)
        (['a', 'b'], ['c'])

    """
    state = _FanIn[T](start_soon, require_limit(limit, "limit"))
    state.branches = tuple(FanInBranch(source, state) for source in sources)
    return list(state.branches)
