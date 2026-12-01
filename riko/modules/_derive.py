# vim: sw=4:ts=4:expandtab
"""Derives module subtypes, loop behavior, and sequential input-stream reading."""

from __future__ import annotations

from typing import TYPE_CHECKING

from riko.types._enums import BasicCastType
from riko.types.modules import (
    ModuleSubtype,
    ModuleSubtypes,
    ModuleType,
    OperatorReturnKind,
)

from ._inference import FIX_HINT, gen_return_inferences

if TYPE_CHECKING:
    from riko.types._wrappers import ModuleParser

SEQUENTIAL_READERS = frozenset({"join", "union"})


# Keep this module independent of riko.ext. It is imported while riko.modules is still
# initializing.
def _get_operator_subtypes(pipe: ModuleParser) -> tuple[ModuleSubtype, ModuleSubtypes]:
    subtype: ModuleSubtype | None = None
    subtypes: set[ModuleSubtype] = set()
    reasons: list[str] = []

    for inference in gen_return_inferences(pipe):
        kind = inference.kind

        if inference.reason:
            reasons.append(inference.reason)

        if kind == OperatorReturnKind.NONSTREAM:
            subtype = subtype or "aggregator"
            subtypes.add(subtype)
        elif kind == OperatorReturnKind.STREAM:
            subtype = subtype or "composer"
            subtypes.add("composer")

        # An operator may support both return forms.
        if subtype and subtypes == {"aggregator", "composer"}:
            break

    if subtype is None:
        name = getattr(pipe, "__name__", type(pipe).__name__)
        qualified_name = f"{pipe.__module__}.{name}"
        msg = f"No supported subtypes found for {qualified_name}"

        if reasons:
            msg += f": {'; '.join(reasons)}"

        raise TypeError(f"{msg}. {FIX_HINT}")

    return subtype, frozenset(subtypes)


def is_loopable(name: str, module_type: ModuleType | str) -> bool:
    return module_type == "processor" and name != "input"


def has_sequential_inputs(name: str) -> bool:
    return name in SEQUENTIAL_READERS


def get_module_subtypes(
    pipe: ModuleParser,
    module_type: ModuleType | str,
    ftype: BasicCastType | None = None,
    **kwargs: object,
) -> tuple[ModuleSubtype, ModuleSubtypes]:
    if module_type == "processor":
        none_ftype = ftype == BasicCastType.NONE
        subtype = "source" if none_ftype else "transformer"
        result: tuple[ModuleSubtype, ModuleSubtypes] = subtype, frozenset({subtype})
    elif module_type == "splitter":
        result = "splitter", frozenset({"splitter"})
    else:
        result = _get_operator_subtypes(pipe)

    return result
