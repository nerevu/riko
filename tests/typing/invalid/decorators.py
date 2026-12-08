# vim: sw=4:ts=4:expandtab
"""Provides decorator calls the type checker must reject."""

from __future__ import annotations

from typing import TYPE_CHECKING

from riko.modules._decorators import operator, processor, splitter

if TYPE_CHECKING:
    from riko.types._streams import Cascade, Item, Stream


def fixed_processor(item: Item, extraction: object, objconf: object) -> str:
    return str(item)


def fixed_operator(stream: Stream, extraction: object, tuples: object) -> int:
    return len(list(stream))


def fixed_splitter(stream: Stream, extraction: object, tuples: object) -> Cascade:
    return iter([stream])


def check_fixed_arity_parsers() -> None:
    processor()(fixed_processor)  # pyright: ignore[reportArgumentType, reportCallIssue]
    operator()(fixed_operator)  # pyright: ignore[reportArgumentType, reportCallIssue]
    splitter(objectify=False)(fixed_splitter)  # pyright: ignore[reportArgumentType, reportCallIssue]
