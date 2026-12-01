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
    from riko.types._wrappers import Func, ModuleParser

SEQUENTIAL_READERS = frozenset({"join", "union"})


def get_qualified_name(func: Func[object]) -> str:
    """
    Gets a function's fully qualified name.

    Args:
        func: The function to name.

    Returns:
        ``module.qualname``, or the qualified name alone when the module is ``None``.

    Examples:
        >>> def double(item):
        ...     return item
        >>> get_qualified_name(double)
        'riko.modules._derive.double'
        >>> double.__module__ = None
        >>> get_qualified_name(double)
        'double'

    """
    name = getattr(func, "__qualname__", type(func).__name__)
    module = getattr(func, "__module__", None)
    return name if module is None else f"{module}.{name}"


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
        msg = f"No supported subtypes found for {get_qualified_name(pipe)}"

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
