"""Missing-value and stream-state sentinel types."""

from __future__ import annotations

from enum import Enum, auto

from typing_extensions import TypeIs


# Python 3.15: a built-in sentinel replaces `MissingType` and its `__reduce__`
class MissingType:
    def __repr__(self) -> str:
        return "<MISSING>"

    def __reduce__(self) -> str:
        return "MISSING"


MISSING = MissingType()


class StreamState(Enum):
    PENDING = auto()
    DONE = auto()


def is_missing_type(val: object) -> TypeIs[MissingType]:
    return val is MISSING
