# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the runners that await sync or async callables."""

from __future__ import annotations

import threading
from functools import partial
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING
from unittest.mock import ANY, patch

import pytest

from riko.bado._backend import CapacityLimiter
from riko.bado._backend import asyncify as backend_asyncify
from riko.bado._util import async_partial, asyncify, maybe_async
from riko.base._guards import is_async_callable
from tests import async_test

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from riko.types._wrappers import AsyncFunc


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
