# vim: sw=4:ts=4:expandtab
"""Provides decorator calls whose result types the type checker must accept."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, assert_type

from riko.modules._decorators import processor
from riko.types._wrappers import SyncProcessorWrapper

if TYPE_CHECKING:
    from riko.types._streams import Item


def shout(item: Item, *args: object, **kwargs: object) -> str:
    return str(item).upper()


def check_bare_and_called_forms() -> None:
    assert_type(processor(shout), SyncProcessorWrapper)
    assert_type(processor(), processor[Literal[False]])
