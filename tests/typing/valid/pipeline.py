# vim: sw=4:ts=4:expandtab
"""Provides pipeline chains whose item types the type checker must accept."""

from __future__ import annotations

from typing import assert_type

from riko.runtime._pipeline import Pipeline
from riko.types._streams import Item


def check_chaining_yields_the_last_nodes_type() -> None:
    strings = Pipeline().map(str)
    lengths = strings | Pipeline().map(len)
    assert_type(lengths, Pipeline[int])
    assert_type(strings | "count", Pipeline[Item])
    assert_type(strings.pipe("count"), Pipeline[Item])
    assert_type(strings.count(), Pipeline[Item])
