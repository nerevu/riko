# vim: sw=4:ts=4:expandtab
"""
Immutable execution settings a pipeline runs with.

Examples:
    Basic usage::

        >>> from riko import ExecutionSettings, Pipeline
        >>>
        >>> pipeline = Pipeline.from_module("hash").with_execution(concurrency=2)
        >>> pipeline.settings == ExecutionSettings(concurrency=2)
        True

"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import cached_property
from math import inf, isnan
from typing import TYPE_CHECKING, Literal, NamedTuple

from attrs import define, field

from riko.base._config import Limit, get_worker_cnt, require_limit
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError, build_type_message
from riko.base._iterutils import gen_non_null
from riko.base._require_guards import (
    def_from_require,
    require_instance,
    validator_from_require,
)
from riko.base._tee import TeeLimits
from riko.base._typing import require_enum
from riko.types._enums import Executor
from riko.types._frozendict import FrozenDict, mapping_converter

if TYPE_CHECKING:
    from riko.types._events import EventSink

__all__ = ["DEF_EXECUTION_SETTINGS", "AsyncPolicy", "ExecutionSettings", "SyncPolicy"]

_CONCURRENCY_FORMS = "an int, math.inf, 'auto', or None"
_NO_OVERRIDES: FrozenDict[str, Limit] = FrozenDict()
_OVERRIDE_GUARDS: Mapping[str, Callable[[object, str], Limit]] = {
    "branch_buffer": require_limit
}
_EXPECTED_OVERRIDES = ", ".join(_OVERRIDE_GUARDS)


class SyncPolicy(NamedTuple):
    """
    How a synchronous run maps a loopable node's items.

    Attributes:
        executor: The effective executor (never ``AUTO``).
        worker_cnt: The pool size, or ``None`` to run items sequentially without a pool.

    """

    executor: Executor
    worker_cnt: int | None


class AsyncPolicy(NamedTuple):
    """
    How an asynchronous run maps a loopable node's items.

    Attributes:
        limit: The limit on items in flight at once, or ``math.inf`` for no limit.
            Shared by every loopable node. ``1`` runs items sequentially.

        inline: Whether a synchronous pipe runs on the event-loop thread instead of a
            worker thread.

    """

    limit: Limit
    inline: bool


def _require_concurrency(
    value: object, what: str | None = "value", **_
) -> Limit | Literal["auto"]:
    if value == "auto":
        concurrency: Limit | Literal["auto"] = "auto"
    else:
        concurrency = require_limit(value, what, expected=_CONCURRENCY_FORMS)

    return concurrency


def _require_timeout(value: object, what: str | None = "value", **_) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(build_type_message(what, "a number", value))
    elif isnan(value) or value < 0:
        raise ValueError(f"{what} must not be negative or NaN, got {value}")

    return value


def _executor(value: Executor | str) -> Executor:
    what = "ExecutionSettings 'executor'"
    return require_enum(Executor, value, what=what, error=ValueError)


def _build_limit_pair(pair: tuple[str, object]) -> tuple[str, Limit]:
    key, value = pair
    return key, _OVERRIDE_GUARDS[key](value, f"override {key!r}")


def _freeze_overrides(overrides: Mapping[str, object]) -> FrozenDict[str, Limit]:
    _unknown = set(overrides).difference(_OVERRIDE_GUARDS)

    if unknown := sorted(_unknown):
        msg = "unknown override(s) {0}. Expected one of {1}"
        raise ValueError(msg.format(unknown, _EXPECTED_OVERRIDES))

    return FrozenDict(gen_non_null(overrides.items(), _build_limit_pair, cmp_pos=1))


_concurrency = def_from_require(
    _require_concurrency, what="ExecutionSettings 'concurrency'"
)
_is_bool = validator_from_require(require_instance, bool, error=TypeError)
_is_timeout = validator_from_require(_require_timeout)
_overrides = mapping_converter(
    _freeze_overrides,
    Mapping[str, object],
    what="ExecutionSettings 'overrides'",
    error=TypeError,
)


@define(frozen=True, slots=True)
class ExecutionSettings:
    """
    How a pipeline run executes its per-item work.

    Attributes:
        executor: Where per-item work runs: ``"auto"``, ``"inline"``, ``"thread"``, or
            ``"process"``.

        concurrency: Max number of items a module can work on at once across the whole
            run. Shared by every item-wise (loopable) node. ``"auto"`` sizes it based on
            the machine. ``math.inf`` sets no limit on an asynchronous run, and gives a
            synchronous run the same pool size as ``"auto"``. ``None`` runs items
            sequentially.

        ordered: Whether mapped results retain source order.

        event_sink: The sink that receives the run's events, or ``None`` to discard
            them.

        shutdown_timeout: The bound, in seconds, on cleanup under asynchronous
            iteration, and on how long to give stopped worker processes, cumulatively,
            before killing under synchronous iteration any that are still running.
            ``math.inf`` means no bound. Default: 30 seconds, or
            ``RIKO_SHUTDOWN_TIMEOUT`` when set.

        strict: How split nodes check their branches. It sets two independent checks:

            - Counts: ``True`` requires each splitter port to yield the same number of
              items it consumes (similar to ``zip(…, strict=True)``). ``False`` works
              like ``zip``, and yields until whichever of the input or output runs out
              first.

            - Buffer: determines what happens when a ``split`` branch needs a new item
              while a sibling already has the maximum number of items queued. ``True``
              checks if source has another item, and fails if it does. ``False`` fails
              immediately, even if the source has no items left.

        overrides: Process settings this run replaces. A ``None`` value removes that
            override. Must be one of:

            - ``branch_buffer``: the max number of items a split branch may fall behind,
              or ``math.inf`` for no limit. Replaces ``RIKO_BRANCH_BUFFER``.

    Raises:
        ValueError: If ``concurrency`` is below one, ``shutdown_timeout`` is negative or
            NaN, ``executor`` names no known executor, ``overrides`` names an unknown
            setting, or an override is below one.

        TypeError: If ``concurrency``, ``ordered``, ``shutdown_timeout``, ``strict``,
            ``overrides``, or an override has the wrong type.

    Examples:
        >>> settings = ExecutionSettings(executor="thread", concurrency=4)
        >>> settings.executor, settings.concurrency
        (<Executor.THREAD: 'thread'>, 4)

    """

    executor: Executor = field(default=Executor.AUTO, converter=_executor)
    concurrency: Limit | Literal["auto"] | None = field(
        default=None, converter=_concurrency
    )
    ordered: bool = field(default=True, validator=_is_bool)
    event_sink: EventSink | None = field(default=None, repr=False)
    shutdown_timeout: float = field(
        default=config.shutdown_timeout, validator=_is_timeout
    )
    strict: bool = field(default=False, validator=_is_bool)
    overrides: FrozenDict[str, Limit] = field(
        default=_NO_OVERRIDES, converter=_overrides
    )

    @cached_property
    def sync_policy(self) -> SyncPolicy:
        """
        Where a synchronous run's per-item work runs and how wide it fans out.

        - ``AUTO`` maps across threads only when ``concurrency`` asks for more than
          one item in flight
        - ``INLINE`` never opens a pool.
        - ``THREAD`` and ``PROCESS`` open a pool, even if ``concurrency`` is ``None``
          (i.e., one item at a time).

        ``concurrency="auto"`` sizes the pool from the machine's cores, as does
        ``math.inf``, since a pool cannot hold unlimited workers.

        Examples:
            >>> ExecutionSettings().sync_policy
            SyncPolicy(executor=<Executor.INLINE: 'inline'>, worker_cnt=None)
            >>> ExecutionSettings(concurrency=4).sync_policy
            SyncPolicy(executor=<Executor.THREAD: 'thread'>, worker_cnt=4)
            >>> ExecutionSettings(concurrency="auto").sync_policy.worker_cnt > 1
            True

        """
        executor, concurrency = self.executor, self.concurrency
        is_sized = concurrency in ("auto", inf)
        is_wide = is_sized or (isinstance(concurrency, int) and concurrency > 1)

        if executor is Executor.INLINE or (executor is Executor.AUTO and not is_wide):
            policy = SyncPolicy(Executor.INLINE, None)
        else:
            chosen = Executor.THREAD if executor is Executor.AUTO else executor

            if is_sized:
                worker_cnt = get_worker_cnt(threads=chosen is Executor.THREAD)
            elif isinstance(concurrency, int):
                worker_cnt = concurrency
            else:
                worker_cnt = 1

            policy = SyncPolicy(chosen, worker_cnt)

        return policy

    @property
    def tee_limits(self) -> TeeLimits:
        """
        A run's branch buffer and ``strict`` setting, for its split nodes.

        The buffer is the most items a branch may queue: the ``branch_buffer`` override,
        else ``RIKO_BRANCH_BUFFER``. ``strict`` decides whether a full branch first
        checks the source for another item before failing (see ``TeeLimits``).

        Examples:
            >>> from riko.base._config import settings
            >>>
            >>> overrides = {"branch_buffer": 8}
            >>> ExecutionSettings(strict=True, overrides=overrides).tee_limits
            TeeLimits(buffer=8, strict=True)
            >>> ExecutionSettings().tee_limits.buffer == settings.branch_buffer
            True

        """
        buffer = self.overrides.get("branch_buffer", config.branch_buffer)
        return TeeLimits(buffer=buffer, strict=self.strict)

    def validate_async(self) -> None:
        """
        Validates that asynchronous execution can run with these settings.

        Raises:
            InvalidPipelineError: If the settings name the process executor, which
                asynchronous iteration cannot use.

        Examples:
            >>> ExecutionSettings(concurrency=4).validate_async()
            >>> ExecutionSettings(executor="process").validate_async()
            Traceback (most recent call last):
            riko.exceptions.InvalidPipelineError: ...requires synchronous execution

        """
        if self.executor is Executor.PROCESS:
            msg = "the process executor requires synchronous execution"
            raise InvalidPipelineError(msg)

    @cached_property
    def async_policy(self) -> AsyncPolicy:
        """
        How many items an asynchronous run keeps in flight per run.

        ``AUTO`` stays sequential unless ``concurrency`` is set. An explicit
        ``INLINE`` or ``THREAD`` executor without a ``concurrency`` keeps one item
        in flight on that executor. ``INLINE`` also keeps synchronous pipes on the
        event-loop thread. ``concurrency="auto"`` keeps the default concurrency
        limit in flight, and ``math.inf`` sets no limit.

        Raises:
            InvalidPipelineError: If the settings name the process executor, which
                asynchronous iteration cannot use.

        Examples:
            >>> from math import inf
            >>>
            >>> ExecutionSettings(concurrency=4).async_policy
            AsyncPolicy(limit=4, inline=False)
            >>> ExecutionSettings(concurrency="auto").async_policy.limit > 1
            True
            >>> ExecutionSettings(concurrency=inf).async_policy
            AsyncPolicy(limit=inf, inline=False)

        """
        self.validate_async()
        executor, concurrency = self.executor, self.concurrency

        if concurrency == "auto":
            limit = config.concurrency_limit
        elif concurrency is None:
            limit = 1
        else:
            limit = concurrency

        return AsyncPolicy(limit, executor is Executor.INLINE)


DEF_EXECUTION_SETTINGS = ExecutionSettings()
