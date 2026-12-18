"""Missing-value and stream-state sentinel types."""

from __future__ import annotations

from enum import Enum, auto

from typing_extensions import TypeIs


# typing_extensions.sentinel (as of typing-extensions 4.16, basedpyright 1.40) fails
# type checking: basedpyright rejects its repr= form in annotations, and isinstance on
# it does not narrow. Replace once basedpyright accepts that form and narrows it, and
# switch to the built-in sentinel once the floor reaches Python 3.15.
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
