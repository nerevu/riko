"""Provides central project policy, tunable runtime settings, and shared constants."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from math import inf, isinf, isnan
from multiprocessing import cpu_count
from os import environ
from sys import float_info
from types import MappingProxyType
from typing import TYPE_CHECKING

from ._exceptions import build_type_message
from ._logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping
    from logging import Logger

logger: Logger = get_logger(__name__)

type Limit = int | float

_MAX_MIB = float_info.max / 1024**2
INPUT_PORT = "_INPUT"
OUTPUT_PORT = "_OUTPUT"
DEFAULT_OUTPUT = "default"
OTHER_PORT = "_OTHER"
OUTPUT_MODULE = "output"
SUBPIPE_TYPE = "pipe"
BUILTIN_PROVIDER = "riko"
LINE_LENGTH = 88
RUFF_FORMAT_TIMEOUT = 30
SINK_NAMES: frozenset[str] = frozenset({OUTPUT_MODULE, "write"})
PIPE_ID_PREFIXES: tuple[str, ...] = ("pipe_", "pipe:")
ASYNC_DOCTEST_MARKERS: tuple[str, ...] = ("async", "bado")
ASYNC_EXTRA: frozenset[str] = frozenset({"anyio", "asyncer", "httpx"})

DUPLICATE_BASENAMES: frozenset[str] = frozenset(
    {"_async.py", "_sync.py", "_logging.py", "modules.py"}
)

FOREVER_ITEM: Mapping[str, bool] = MappingProxyType({"forever": True})


def get_worker_cnt(length: int = 0, *, threads: bool = True) -> int:
    """
    Computes a worker pool size, capped at the core count (doubled for threads).

    Keyword Args:
        length: The number of items to spread across the pool, or zero when unknown.
        threads: Whether the pool uses threads rather than processes.

    Returns:
        The worker count.

    Examples:
        >>> from multiprocessing import cpu_count
        >>>
        >>> get_worker_cnt(1)
        1
        >>> get_worker_cnt() == 2 * get_worker_cnt(threads=False)
        True
        >>> get_worker_cnt(10_000) == get_worker_cnt(0) == 2 * cpu_count()
        True
        >>> get_worker_cnt(10_000, threads=False) == cpu_count()
        True

    """
    multiplier = 2 if threads else 1
    maximum = cpu_count() * multiplier
    return min(length, maximum) if length else maximum


def require_int(
    value: object,
    what: str | None = "value",
    expected: str = "an integer",
    error: type[Exception] = TypeError,
    minimum: int | None = None,
) -> int:
    """
    Requires a whole number: an ``int`` that is not a ``bool``.

    Args:
        value: The candidate number.

    Keyword Args:
        what: The name the error message gives the value (default: "value").
        expected: What the error message says the value must be (default: "an integer").
        error: The exception raised when ``value`` isn't a whole number.
        minimum: The smallest whole number allowed, or ``None`` for no bound.

    Returns:
        The number, unchanged.

    Raises:
        error: If ``value`` is a bool or not an ``int`` (``math.inf`` included).
        ValueError: If ``value`` is below ``minimum``.

    Examples:
        >>> require_int(4)
        4
        >>> require_int(True, "limit")
        Traceback (most recent call last):
        ...
        TypeError: limit must be an integer, not bool

    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise error(build_type_message(what, expected, value))
    elif minimum is not None and value < minimum:
        raise ValueError(f"{what} must be at least {minimum}, got {value}")

    return value


def require_limit(
    value: object,
    what: str | None = "limit",
    minimum: int = 1,
    expected: str = "an integer or math.inf",
) -> Limit:
    """
    Requires a whole-number limit of at least ``minimum``, or ``math.inf``.

    Args:
        value: The candidate limit.

    Keyword Args:
        what: The name the error messages give the limit (default: "limit").
        minimum: The smallest whole number allowed (default: 1).
        expected: Accepted type forms (default: "an integer or math.inf").

    Returns:
        The limit, unchanged.

    Raises:
        TypeError: If ``value`` is a bool, not a number, or a float other than
            ``math.inf``.

        ValueError: If ``value`` is an integer below ``minimum``.

    Examples:
        >>> from math import inf
        >>>
        >>> require_limit(4), require_limit(inf)
        (4, inf)
        >>> require_limit(0, "buffer", minimum=0)
        0

    """
    if isinstance(value, float) and value == inf:
        limit: Limit = value
    else:
        limit = require_int(value, what, expected=expected, minimum=minimum)

    return limit


def as_maxsize(bound: Limit) -> int | None:
    """
    Gets the ``lru_cache`` or ``deque`` ``maxsize`` for a bound; ``inf`` is unbounded.

    Args:
        bound: A whole-number bound, or ``inf`` for no bound.

    Returns:
        The bound as an int, or ``None`` when it is infinite.

    Examples:
        >>> from math import inf
        >>>
        >>> as_maxsize(32)
        32
        >>> as_maxsize(inf)

    """
    return None if bound == inf else int(bound)


@dataclass(frozen=True, slots=True)
class Settings:
    """Operator-tunable runtime defaults, overridable via ``RIKO_*`` env vars."""

    concurrency_limit: Limit = 16
    node_threads: int = 40
    item_thread_limit: Limit = 40
    streaming_threshold_mib: float = 8.0
    encoding: str = "utf-8"
    discovery_timeout: int = 10
    fetch_timeout: float = 30.0
    shutdown_timeout: float = 30.0
    exchange_api: str = "https://openexchangerates.org/api/latest.json"
    pickled_call_cache_size: Limit = 32
    parsed_date_cache_size: Limit = 1024
    strict_check_cache_size: Limit = 512
    return_kinds_cache_size: Limit = 256
    benchmark_delay: float = 0.1
    benchmark_worker_cnt: int = 0
    branch_buffer: Limit = 1024
    yield_interval: float = 0.001


def _warn_ignored(key: str, raw: object, expected: str) -> None:
    """Logs that the ``key`` override ``raw`` is ignored, saying what was expected."""
    logger.warning("ignoring %s=%r: %s", key, raw, expected)


def _env_int[D: int | None](
    env: Mapping[str, str], key: str, default: D, *, minimum: int | None = None
) -> int | D:
    """
    Reads an integer ``RIKO_*`` override.

    A malformed value or one below ``minimum`` logs a warning and keeps ``default``.
    """
    value = default

    if (raw := env.get(key)) is not None:
        try:
            parsed = int(raw)
        except ValueError:
            _warn_ignored(key, raw, "expected an integer")
        else:
            if minimum is not None and parsed < minimum:
                _warn_ignored(key, raw, f"expected at least {minimum}")
            else:
                value = parsed

    return value


def _env_bound(
    env: Mapping[str, str], key: str, default: Limit, *, minimum: int
) -> Limit:
    """
    Reads a whole-number bound ``RIKO_*`` override (``inf`` means no bound).

    A malformed, fractional, NaN, or negative value; or one below ``minimum``, logs a
    warning and keeps ``default``.
    """
    raw, value = env.get(key), default

    if raw is not None:
        try:
            try:
                parsed = int(raw)
            except ValueError:
                parsed = float(raw)

            value = require_limit(parsed, key, minimum=minimum)
        except (ValueError, TypeError) as error:
            _warn_ignored(key, raw, str(error))

    return value


def _env_float(
    env: Mapping[str, str],
    key: str,
    default: float,
    *,
    positive: bool = False,
    finite: bool = False,
    maximum: float = inf,
) -> float:
    """
    Reads a non-negative number ``RIKO_*`` override (``inf`` means no bound).

    Logs a warning and keeps ``default`` for:
        - A malformed, negative, or NaN value
        - zero when ``positive`` is set
        - ``inf`` when ``finite`` is set
        - a value above ``maximum`` (e.g., one too large to convert to bytes)
    """
    raw, value, parsed = env.get(key), default, None

    if raw is not None:
        try:
            parsed = float(raw)
        except ValueError:
            _warn_ignored(key, raw, "expected a number")

        if parsed is None:
            pass
        elif isnan(parsed) or parsed < 0:
            _warn_ignored(key, raw, "expected a non-negative number")
        elif positive and parsed == 0:
            _warn_ignored(key, raw, "expected a positive number")
        elif finite and isinf(parsed):
            _warn_ignored(key, raw, "expected a finite number")
        elif parsed > maximum:
            _warn_ignored(key, raw, f"expected at most {maximum}")
        else:
            value = parsed

    return value


def _env_encoding(env: Mapping[str, str], key: str, default: str) -> str:
    """
    Reads a text encoding ``RIKO_*`` override.

    An encoding Python does not know logs a warning and keeps ``default``.
    """
    value = default

    if (raw := env.get(key)) is not None:
        try:
            codecs.lookup(raw)
        except LookupError:
            _warn_ignored(key, raw, "unknown encoding")
        else:
            value = raw

    return value


def _env_str(env: Mapping[str, str], key: str, default: str) -> str:
    """Reads a string ``RIKO_*`` override, falling back to the default when unset."""
    return env.get(key, default)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """
    Loads ``Settings`` from defaults overlaid with ``RIKO_*`` env vars.

    Keyword Args:
        env: The variables to read (default: the process environment).

    Returns:
        The settings, keeping the default for each malformed or out-of-range value.

    Examples:
        >>> load_settings({"RIKO_NODE_THREADS": "8"}).node_threads
        8

    """
    source = environ if env is None else env
    defaults = Settings()

    return Settings(
        concurrency_limit=_env_bound(
            source, "RIKO_CONCURRENCY_LIMIT", defaults.concurrency_limit, minimum=1
        ),
        node_threads=_env_int(
            source, "RIKO_NODE_THREADS", defaults.node_threads, minimum=0
        ),
        item_thread_limit=_env_bound(
            source, "RIKO_ITEM_THREAD_LIMIT", defaults.item_thread_limit, minimum=1
        ),
        streaming_threshold_mib=_env_float(
            source,
            "RIKO_STREAMING_THRESHOLD_MIB",
            defaults.streaming_threshold_mib,
            finite=True,
            maximum=_MAX_MIB,
        ),
        encoding=_env_encoding(source, "RIKO_ENCODING", defaults.encoding),
        discovery_timeout=_env_int(
            source, "RIKO_DISCOVERY_TIMEOUT", defaults.discovery_timeout, minimum=1
        ),
        fetch_timeout=_env_float(
            source, "RIKO_FETCH_TIMEOUT", defaults.fetch_timeout, positive=True
        ),
        shutdown_timeout=_env_float(
            source, "RIKO_SHUTDOWN_TIMEOUT", defaults.shutdown_timeout
        ),
        exchange_api=_env_str(source, "RIKO_EXCHANGE_API", defaults.exchange_api),
        pickled_call_cache_size=_env_bound(
            source,
            "RIKO_PICKLED_CALL_CACHE_SIZE",
            defaults.pickled_call_cache_size,
            minimum=1,
        ),
        parsed_date_cache_size=_env_bound(
            source,
            "RIKO_PARSED_DATE_CACHE_SIZE",
            defaults.parsed_date_cache_size,
            minimum=1,
        ),
        strict_check_cache_size=_env_bound(
            source,
            "RIKO_STRICT_CHECK_CACHE_SIZE",
            defaults.strict_check_cache_size,
            minimum=1,
        ),
        return_kinds_cache_size=_env_bound(
            source,
            "RIKO_RETURN_KINDS_CACHE_SIZE",
            defaults.return_kinds_cache_size,
            minimum=1,
        ),
        benchmark_delay=_env_float(
            source, "RIKO_BENCHMARK_DELAY", defaults.benchmark_delay
        ),
        benchmark_worker_cnt=_env_int(
            source,
            "RIKO_BENCHMARK_WORKER_CNT",
            defaults.benchmark_worker_cnt,
            minimum=0,
        ),
        branch_buffer=_env_bound(
            source, "RIKO_BRANCH_BUFFER", defaults.branch_buffer, minimum=1
        ),
        yield_interval=_env_float(
            source, "RIKO_YIELD_INTERVAL", defaults.yield_interval
        ),
    )


settings = load_settings()

DEF_CONCURRENCY_LIMIT = settings.concurrency_limit
STREAMING_THRESHOLD_BYTES = int(settings.streaming_threshold_mib * 1024**2)
ENCODING = settings.encoding
