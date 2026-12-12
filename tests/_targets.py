# vim: sw=4:ts=4:expandtab
"""Provides shared write targets and marks for write-session and target tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import pytest

from riko.base._exceptions import InvalidPipelineError
from riko.definitions._write import WriteCapabilities, WriteMode
from riko.types._enums import Backends

WRITE_NODE_PENDING = pytest.mark.xfail(
    strict=True, raises=InvalidPipelineError, reason="write nodes do not execute yet"
)


@dataclass(frozen=True)
class RecordStore:
    """A native keyed target exercising the match-keyed/idempotent branches."""

    backend: ClassVar[Backends] = Backends.AIRTABLE

    def get_capabilities(self, fmt=None) -> WriteCapabilities:
        return WriteCapabilities(
            modes=frozenset(WriteMode),
            match_keyed_modes=frozenset({WriteMode.MERGE, WriteMode.DELETE}),
            idempotent_modes=frozenset({WriteMode.APPEND}),
        )
