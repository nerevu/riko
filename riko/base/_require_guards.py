"""
The ``require_*`` narrowing guards and their attrs adapters.

Each guard narrows a value or raises, and the ``narrow_*``/``def_from_*``/
``validator_from_*`` helpers turn a guard into an attrs converter or validator. It also
reads a TypedDict's required and optional keys, normalizes key lists, and raises on a
pipe call's missing required argument or conf key.
"""

from __future__ import annotations

import ast
import typing
from collections.abc import Callable, Collection, Iterable, Mapping
from functools import partial
from itertools import chain
from math import isinf, isnan
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    Protocol,
    TypeAliasType,
    get_args,
    get_origin,
    is_typeddict,
    overload,
    runtime_checkable,
)

from attrs import Attribute, AttrsInstance, validators
from typing_extensions import TypeForm

from ._exceptions import InvalidPipelineError, build_type_message
from ._funcutils import resolve_default
from ._guards import is_callable, is_mapping, require_mapping
from ._iterutils import gen_instances, sort_stably
from ._recordutils import field_names, required_attrs_keys
from ._typing import gen_union_members

if TYPE_CHECKING:
    from riko.coercion._dynamic_conf import DynamicConf
    from riko.types._enums import StrLike
    from riko.types._wrappers import Func

type AttrsValidator[T] = Callable[[AttrsInstance, Attribute[Any], T], None]
type DefFunc[T, R] = Callable[[T | None], R]
type Require[T, R] = TypeRequire[T, R] | InstanceRequire[T, R]

_KEY_QUALIFIERS = frozenset({"Required", "NotRequired"})


@runtime_checkable
class TypeRequire[T, R](Protocol):
    """
    A guard that narrows a value to ``R``.

    ``what`` names the value in error messages. The ``*_from_require`` helpers turn
    any such guard into an attrs converter or validator.
    """

    def __call__(self, value: T, what: str | None = None) -> R: ...


@runtime_checkable
class InstanceRequire[T, R](Protocol):
    """
    A guard that narrows a value to ``cls``, as ``require_instance`` does.

    The helpers that accept it apply the class first, which also types their result
    for that class.
    """

    def __call__(self, cls: type[R], value: T, what: str | None = None) -> R: ...


@overload
def narrow_from_require[T, R](
    require: InstanceRequire[T, R], cls: type[R], /, **kwargs: object
) -> Callable[[R], R]: ...
@overload
def narrow_from_require[T, R](
    require: Require[object, R], *args: object, accepted: TypeForm[T], **kwargs: object
) -> Callable[[T], R]: ...
@overload
def narrow_from_require[T, R](
    require: Require[T, R], *args: object, **kwargs: object
) -> Callable[[R], R]: ...
def narrow_from_require[R](
    require: Func[R], *args: object, accepted: object = None, **kwargs: object
) -> Func[R]:
    """
    Advertises a typed converter to callers but validates any object at runtime.

    The advertised input is the guard's output type, or ``accepted`` when given.
    ``accepted`` only sets that static type. Each call runs
    ``require(*args, value, **kwargs)``. A class applied before the value (as
    ``require_instance`` takes it) also sets the advertised type.

    Args:
        require: The guard to run on each value.
        args: Arguments applied before the value, such as ``require_instance``'s class.

    Keyword Args:
        accepted: The input type to advertise in place of the guard's output type.
        kwargs: Keyword arguments applied to ``require``, such as ``what``.

    Returns:
        A one-argument converter that returns the guard's result.

    Examples:
        >>> narrow_from_require(require_str, what="name")("abc")
        'abc'
        >>> narrow_from_require(require_instance, int, what="count")(3)
        3
        >>> to_keys = narrow_from_require(normalize_strs, accepted=str)
        >>> to_keys("db")
        ('db',)

    """

    def narrow(value: object) -> R:
        return require(*args, value, **kwargs)

    return narrow


def _get_key_qualifier(annotation: object) -> str | None:
    """Gets the outermost ``Required``/``NotRequired`` of a string annotation."""
    source = getattr(annotation, "__forward_arg__", annotation)
    node = ast.parse(source, mode="eval").body if isinstance(source, str) else None
    head = node.value if isinstance(node, ast.Subscript) else None

    if isinstance(head, ast.Name):
        name = head.id
    elif isinstance(head, ast.Attribute):
        name = head.attr
    else:
        name = None

    return name if name in _KEY_QUALIFIERS else None


def _require_typed_dict_class(item: TypeForm[object]) -> type:
    """Narrows ``item`` to a TypedDict class or raises ``TypeError``."""
    if not (is_typeddict(item) and isinstance(item, type)):
        raise TypeError(f"{item!r} is not a TypedDict")

    return item


def typed_dict_keys[T](item: TypeForm[T]) -> tuple[frozenset[str], frozenset[str]]:
    """
    Gets a TypedDict's required and optional keys.

    A ``Required``/``NotRequired`` qualifier wins over the class's totality, even in a
    string annotation that was never evaluated, which ``__required_keys__`` alone
    can miss.

    Args:
        item: The TypedDict to inspect.

    Returns:
        The required keys, then the optional keys.

    Raises:
        TypeError: If ``item`` is not a TypedDict class.

    Examples:
        >>> from typing import NotRequired, TypedDict
        >>>
        >>> class Embed(TypedDict):
        ...     name: str
        ...     id: NotRequired[str]
        >>>
        >>> required, optional = typed_dict_keys(Embed)
        >>> sorted(required), sorted(optional)
        (['name'], ['id'])

    """
    cls = _require_typed_dict_class(item)
    required = set(cls.__required_keys__)
    optional = set(cls.__optional_keys__)

    for key, annotation in cls.__annotations__.items():
        qualifier = _get_key_qualifier(annotation)

        if qualifier == "Required":
            required.add(key)
            optional.discard(key)
        elif qualifier == "NotRequired":
            optional.add(key)
            required.discard(key)

    return frozenset(required), frozenset(optional)


def require_from_keys(
    required: Collection[str],
    allowed: Collection[str],
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
) -> TypeRequire[Mapping[str, object], dict[str, object]]:
    """
    Builds a guard that requires a mapping's keys to fit explicit key sets.

    Use ``require_from_typed_dict`` or ``require_from_attrs`` instead when the keys
    come from a TypedDict or an attrs class respectively since they derive the key sets.

    Args:
        required: The keys that must be present.
        allowed: The keys that may be present (every required key is allowed).

    Keyword Args:
        what: The name used in error messages.
        error: The exception raised for an unknown or missing key.

    Returns:
        A guard that returns a copy of the mapping.

    Examples:
        >>> require_point = require_from_keys({"x"}, {"y"}, "point")
        >>> require_point({"x": 1, "y": 2})
        {'x': 1, 'y': 2}
        >>> require_point({"y": 2})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...missing point key(s): ['x']
        >>> require_point({"x": 1, "z": 3})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...unknown point key(s): ['z']

    """
    _required = frozenset(required)
    _allowed = _required.union(allowed)
    default_what = what

    def require(
        value: Mapping[str, object], what: str | None = None, **_
    ) -> dict[str, object]:
        """Confirms a mapping has only the allowed keys and all required ones."""
        what = resolve_default(what, default_what)
        keys = set(value)

        if unknown := keys - _allowed:
            raise error(f"unknown {what} key(s): {sorted(unknown)}")
        elif missing := _required - keys:
            raise error(f"missing {what} key(s): {sorted(missing)}")

        return dict(value)

    return require


def require_from_typed_dict[T](
    item: TypeForm[T],
    what: str | None = None,
    *,
    exclude: Collection[str] = (),
    extra: Collection[str] = (),
    error: type[Exception] = InvalidPipelineError,
) -> TypeRequire[Mapping[str, object], T]:
    """
    Builds a guard that requires a mapping's keys to fit a TypedDict.

    Equivalent to ``require_from_form`` if you don't need ``exclude`` or ``extra``.
    Use ``require_from_form`` instead if you need to check against a tuple of
    TypedDicts.

    Args:
        item: The TypedDict whose keys the mapping must fit.

    Keyword Args:
        what: The name used in error messages (default: the TypedDict's name).
        exclude: Keys of ``item`` the mapping must not have.
        extra: Keys outside ``item`` the mapping may also have.
        error: The exception raised for an unknown or missing key.

    Returns:
        A guard that returns the mapping as a new ``item``.

    Raises:
        TypeError: If ``item`` is not a TypedDict class.

    Examples:
        >>> from typing import TypedDict
        >>>
        >>> class Point(TypedDict):
        ...     x: int
        ...     y: int
        >>>
        >>> require_from_typed_dict(Point)({"x": 1, "y": 2})
        {'x': 1, 'y': 2}
        >>> require_from_typed_dict(Point, exclude={"y"})({"x": 1, "y": 2})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...unknown Point key(s): ['y']

    """
    cls = _require_typed_dict_class(item)
    _required, _optional = typed_dict_keys(cls)
    required = _required.difference(exclude)
    allowed = (_required | _optional).difference(exclude).union(extra)
    default_what = resolve_default(what, cls.__name__)
    check = require_from_keys(required, allowed, default_what, error=error)

    def require(value: Mapping[str, object], what: str | None = None, **_) -> T:
        """Confirms a mapping has only the TypedDict's keys and all required ones."""
        return cls(**check(value, what))

    return require


def require_from_attrs[T: AttrsInstance](
    cls: type[T],
    what: str | None = None,
    *,
    exclude: Collection[str] = (),
    not_required: Collection[str] = (),
    extra: Collection[str] = (),
    error: type[Exception] = InvalidPipelineError,
) -> TypeRequire[Mapping[str, object], dict[str, object]]:
    """
    Builds a guard that requires a mapping's keys to fit an attrs ``__init__``.

    Use ``require_instance`` instead to check a ``cls`` instance. This guard checks a
    mapping meant to build one.

    Args:
        cls: The attrs class whose ``__init__`` arguments the mapping must fit.

    Keyword Args:
        what: The name used in error messages (default: the class name).
        exclude: Arguments of ``cls`` the mapping must not have.
        not_required: Required arguments of ``cls`` the mapping may leave out.
        extra: Keys outside ``cls`` the mapping may also have.
        error: The exception raised for an unknown or missing key.

    Returns:
        A guard that returns a copy of the mapping.

    Examples:
        >>> import attrs
        >>>
        >>> @attrs.define
        ... class Point:
        ...     x: int
        ...     y: int
        >>>
        >>> require_from_attrs(Point, not_required={"y"})({"x": 1})
        {'x': 1}
        >>> require_from_attrs(Point, not_required={"y"})({"y": 2})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...missing Point key(s): ['x']
        >>> require_from_attrs(Point, exclude={"y"})({"x": 1, "y": 2})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...unknown Point key(s): ['y']

    """
    excluded = frozenset(exclude)
    required = required_attrs_keys(cls) - excluded - frozenset(not_required)
    allowed = (field_names(cls) - excluded).union(extra)
    default_what = resolve_default(what, cls.__name__)
    return require_from_keys(required, allowed, default_what, error=error)


@overload
def def_from_require[T, R](
    require: TypeRequire[T, R],
    *,
    default: None = ...,
    what: str | None = ...,
    **kwargs: object,
) -> DefFunc[T, R | None]: ...
@overload
def def_from_require[T, D, R](
    require: TypeRequire[T, R], *, default: D, what: str | None = ..., **kwargs: object
) -> DefFunc[T, R | D]: ...
@overload
def def_from_require[T, R](
    require: InstanceRequire[T, R],
    cls: type[R],
    /,
    *,
    default: None = ...,
    what: str | None = ...,
    **kwargs: object,
) -> DefFunc[T, R | None]: ...
@overload
def def_from_require[T, D, R](
    require: InstanceRequire[T, R],
    cls: type[R],
    /,
    *,
    default: D,
    what: str | None = ...,
    **kwargs: object,
) -> DefFunc[T, R | D]: ...
def def_from_require[D, R](
    require: Func[R],
    *args: object,
    default: D | None = None,
    what: str | None = None,
    **kwargs: object,
) -> Func[R | D | None]:
    """
    Adapts a ``require_*`` guard into an attrs converter that ignores ``None``s.

    A ``None`` value becomes ``default``. Anything else is checked with
    ``require(*args, value, **kwargs)``. ``what`` is forwarded only when given.

    Args:
        require: The guard to run on a non-``None`` value.
        args: Arguments applied before the value, such as ``require_instance``'s class.

    Keyword Args:
        default: The result for ``None``.
        what: The name used in the guard's error messages.
        kwargs: Other keyword arguments applied to ``require``, such as ``error``.

    Returns:
        A one-argument attrs converter.

    Examples:
        >>> from riko.base._guards import require_mapping
        >>>
        >>> optional_mapping = def_from_require(require_mapping, error=TypeError)
        >>> optional_mapping(None)
        >>> optional_mapping("abc")
        Traceback (most recent call last):
        ...
        TypeError: value must be a mapping, not str
        >>> optional_count = def_from_require(require_instance, int, default=0)
        >>> optional_count(None), optional_count(3)
        (0, 3)

    """
    extra = resolve_default(what, kwargs, {**kwargs, "what": what})

    def optional(value: object) -> R | D | None:
        return default if value is None else require(*args, value, **extra)

    return optional


def def_from_typed_dict[T, D](
    item: TypeForm[T],
    default: D | None = None,
    what: str | None = None,
    exclude: Collection[str] = (),
    extra: Collection[str] = (),
) -> DefFunc[Mapping[str, object], T | D | None]:
    """
    Adapts a TypedDict to an attrs converter that ignores ``None``s.

    A ``None`` value becomes ``default``. Anything else is checked against the
    TypedDict.

    Args:
        item: The TypedDict whose keys the mapping must fit.

    Keyword Args:
        default: The result for ``None``.
        what: The name used in error messages (default: the TypedDict's name).
        exclude: Keys of ``item`` the mapping must not have.
        extra: Keys outside ``item`` the mapping may also have.

    Returns:
        A one-argument converter.

    Examples:
        >>> from typing import TypedDict
        >>>
        >>> class Point(TypedDict):
        ...     x: int
        >>>
        >>> to_point = def_from_typed_dict(Point, default={"x": 0})
        >>> to_point(None), to_point({"x": 1})
        ({'x': 0}, {'x': 1})

    """
    require = require_from_typed_dict(item, what, exclude=exclude, extra=extra)
    return def_from_require(require, default=default, what=what)


@overload
def narrow_def_from_require[R](
    require: TypeRequire[R, R], default: None = ..., what: str | None = ...
) -> DefFunc[R, R | None]: ...
@overload
def narrow_def_from_require[D, R](
    require: TypeRequire[R, R], default: D, what: str | None = ...
) -> DefFunc[R, R | D]: ...
@overload
def narrow_def_from_require[T, R](
    require: TypeRequire[object, R],
    default: None = ...,
    what: str | None = ...,
    *,
    accepted: TypeForm[T],
) -> DefFunc[T, R | None]: ...
@overload
def narrow_def_from_require[T, D, R](
    require: TypeRequire[object, R],
    default: D,
    what: str | None = ...,
    *,
    accepted: TypeForm[T],
) -> DefFunc[T, R | D]: ...
def narrow_def_from_require[T, D, R](
    require: TypeRequire[T, R],
    default: D | None = None,
    what: str | None = None,
    *,
    accepted: object = None,
) -> Func[R | D | None]:
    """
    Adapts a ``require_*`` guard to a typed attrs converter that ignores ``None``s.

    A ``None`` value becomes ``default``. Anything else is checked with ``require``.
    The advertised input is the guard's output type, or ``accepted`` when given.
    ``accepted`` only sets that static type.

    Args:
        require: The guard to run on a value that isn't ``None``.

    Keyword Args:
        default: The result for ``None``.
        what: The name used in the guard's error messages.
        accepted: The input type to advertise in place of the guard's output type.

    Returns:
        A one-argument attrs converter.

    Examples:
        >>> to_keys = narrow_def_from_require(normalize_strs, (), accepted=str)
        >>> to_keys(None)
        ()
        >>> to_keys("db")
        ('db',)

    """
    kwargs = resolve_default(what, fallback={"what": what})

    def optional(value: T | None) -> R | D | None:
        return default if value is None else require(value, **kwargs)

    return optional


def validator_from_require(
    require: Func[object], *args: object, optional: bool = False, **kwargs: object
) -> AttrsValidator[object]:
    """
    Adapts a ``require_*`` guard into an attrs field validator.

    The validator calls ``require(*args, value, label, **kwargs)``, so ``args`` are
    applied before the value as with ``functools.partial``. The label names the
    class and field.

    Args:
        require: The guard to run on the field's value.
        args: Positional arguments passed before the value.

    Keyword Args:
        optional: Whether ``None`` skips the check.
        kwargs: Keyword arguments passed to ``require``.

    Returns:
        An attrs validator.

    Examples:
        >>> import attrs
        >>>
        >>> is_bool = validator_from_require(require_instance, bool, error=TypeError)
        >>>
        >>> @attrs.define
        ... class Settings:
        ...     ordered: bool = attrs.field(validator=is_bool)
        >>>
        >>> Settings(ordered=1)
        Traceback (most recent call last):
        ...
        TypeError: Settings 'ordered' must be of type bool, not int

    """

    def validator(
        instance: AttrsInstance, field: Attribute[object], value: object
    ) -> None:
        label = f"{type(instance).__name__} '{field.name}'"
        require(*args, value, label, **kwargs)

    return validators.optional(validator) if optional else validator


def validator_from_typed_dict[T](
    item: TypeForm[T],
    what: str | None = None,
    optional: bool = False,
    exclude: Collection[str] = (),
    extra: Collection[str] = (),
) -> AttrsValidator[object]:
    """
    Builds an attrs validator that checks a mapping's keys against a TypedDict.

    Args:
        item: The TypedDict whose keys the mapping must fit.

    Keyword Args:
        what: The name used in error messages (default: the TypedDict's name).
        optional: Whether ``None`` skips the check.
        exclude: Keys of ``item`` the mapping must not have.
        extra: Keys outside ``item`` the mapping may also have.

    Returns:
        An attrs validator.

    Examples:
        >>> import attrs
        >>>
        >>> from typing import TypedDict
        >>>
        >>> class Point(TypedDict):
        ...     x: int
        >>>
        >>> @attrs.define
        ... class Shape:
        ...     origin: dict = attrs.field(validator=validator_from_typed_dict(Point))
        >>>
        >>> Shape({"x": 1}).origin
        {'x': 1}
        >>> Shape({"y": 1})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...unknown Shape 'origin' key(s)...

    """
    require = require_from_typed_dict(item, what, exclude=exclude, extra=extra)
    return validator_from_require(require, optional=optional)


def require_instance[T](
    cls: type[T],
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> T:
    """
    Narrows ``value`` to an instance of ``cls``, or raises ``error`` otherwise.

    Use ``require_from_form`` instead to pass an alias or union of classes. Combine with
    ``validator_from_require`` or ``def_from_require`` to build an attrs validator or
    converter for one class.

    Args:
        cls: The class ``value`` must be an instance of.
        value: The value to check.

    Keyword Args:
        what: The name used in the error message.
        error: The exception raised when ``value`` isn't a ``cls``.

    Returns:
        ``value`` typed as ``cls``.

    Raises:
        error: If ``value`` isn't an instance of ``cls``.

    Examples:
        >>> require_instance(str, "a")
        'a'
        >>> require_instance(str, 1)
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: ...value must be of type str, not int

    """
    if not isinstance(value, cls):
        raise error(build_type_message(what, f"of type {cls.__name__}", value))

    return value


@overload
def require_instances[K, T](
    cls: type[T],
    value: Mapping[K, object],
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> dict[K, T]: ...
@overload
def require_instances[T](
    cls: type[T],
    value: Iterable[object],
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Iterable[T]: ...
def require_instances[K, T](
    cls: type[T],
    value: Mapping[K, object] | Iterable[object],
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> dict[K, T] | Iterable[T]:
    """
    Narrows every value of a mapping or iterable to an instance of ``cls``.

    Args:
        cls: The class every value must be an instance of.
        value: The mapping or iterable to check.

    Keyword Args:
        what: The name used in error messages.
        error: The exception raised for a value that isn't a ``cls``.

    Returns:
        A new dict for a mapping, else a list, of the checked values.

    Raises:
        error: If any value isn't an instance of ``cls``. Names the offending key or
            position so a caller can tell which entry failed.

    Examples:
        >>> require_instances(int, {"a": 1})
        {'a': 1}
        >>> require_instances(int, {"a": 1, "b": "x"}, "count", error=TypeError)
        Traceback (most recent call last):
        ...
        TypeError: count 'b' must be of type int, not str

    """
    if is_mapping(value):
        items = value.items()
        result = {
            k: require_instance(cls, v, f"{what} {k!r}", error=error) for k, v in items
        }
    else:
        items = enumerate(value)
        result = [
            require_instance(cls, v, f"{what} position {k!r}", error=error)
            for k, v in items
        ]

    return result


require_str = partial(require_instance, str)


@overload
def require_callable[F: Func[object]](
    value: F | None,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> F: ...
@overload
def require_callable(
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Func[object]: ...
def require_callable(
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Func[object]:
    """
    Requires ``value`` to be callable.

    A callable whose truth value is false passes, since only calling it matters.

    Args:
        value: The value to check.

    Keyword Args:
        what: The name used in the error message.
        error: The exception raised when ``value`` isn't callable.

    Returns:
        ``value`` typed as a callable.

    Raises:
        error: If ``value`` isn't callable.

    Examples:
        >>> require_callable(len, "func")
        <built-in function len>
        >>> require_callable(0, "func")
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: ...func must be callable, not int

    """
    if not is_callable(value):
        raise error(build_type_message(what, "callable", value))

    return value


def require_nonblank_str(
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> str:
    """
    Narrows ``value`` to a string with at least one non-whitespace character.

    Args:
        value: The value to check.

    Keyword Args:
        what: The name used in the error message.
        error: The exception raised when ``value`` isn't such a string.

    Returns:
        ``value`` typed as ``str``.

    Raises:
        error: If ``value`` isn't a string, or is empty or only whitespace.

    Examples:
        >>> require_nonblank_str(" a ", "node 'id'")
        ' a '
        >>> require_nonblank_str(" ", "node 'id'")
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: ...node 'id' must not be blank

    """
    text = require_str(value, what, error=error)

    if not text.strip():
        raise error(f"{what} must not be blank")

    return text


def _validate_form_leaves(
    leaves: tuple[object, ...], classes: tuple[type, ...], arms: tuple[object, ...]
) -> None:
    """Validates that each union member of a form is a class, TypedDict, or Literal."""
    if _aliases := tuple(gen_instances(leaves, TypeAliasType)):
        aliases = ", ".join(map(repr, _aliases))
        msg = f"alias {aliases} refers to a name that is not available at runtime, "
        raise TypeError(msg + "such as one imported only for type checking")
    elif _unsupported := set(leaves).difference(classes, arms):
        unsupported = ", ".join(map(repr, sort_stably(_unsupported)))

        if len(_unsupported) > 1:
            raise TypeError(f"{unsupported} are not classes, TypedDicts, or Literals")
        else:
            raise TypeError(f"{unsupported} is not a class, TypedDict, or Literal")


def _build_union_check(
    classes: tuple[type, ...],
    shapes: tuple[type, ...],
    literals: tuple[object, ...],
    is_member: Callable[[object], bool],
    error: type[Exception],
) -> Callable[[object, str], object]:
    """Builds the check for a union of classes, TypedDicts, and Literal values."""
    is_mappable = len(shapes) < len(classes)
    names = [cls.__name__ for cls in shapes] + (["mapping"] if is_mappable else [])
    names += [repr(arg) for arg in literals]
    expected = f"of type {' | '.join(names)}" if shapes or literals else "a mapping"

    def check(value: object, what: str) -> object:
        member_or_shape = is_member(value) or isinstance(value, shapes)

        if not (member_or_shape or (is_mappable and is_mapping(value))):
            raise error(build_type_message(what, expected, value))

        return value

    return check


def _build_literal_check(
    literals: tuple[object, ...],
    is_member: Callable[[object], bool],
    error: type[Exception],
) -> Callable[[object, str], object]:
    """Builds the check for a union of Literal values alone."""
    accepted = ", ".join(map(str, literals))

    def check(value: object, what: str, /) -> object:
        if not is_member(value):
            raise error(f"Invalid {what}: {value!r}. Expected one of {accepted}")

        return value

    return check


def require_from_form[T](
    form: TypeForm[T],
    what: str | None = None,
    *,
    error: type[Exception] = InvalidPipelineError,
) -> TypeRequire[object, T]:
    """
    Builds a guard that narrows a value to a type.

    Use it when all you have is the type, such as a union or an alias of one:

    - An alias is checked as the type it names.
    - A lone class is checked with ``require_instance``.
    - A lone TypedDict is checked with ``require_from_typed_dict``, so unknown and
      missing keys raise.
    - A ``Literal`` is checked by value and type, so ``Literal[1]`` rejects ``True``
      even though ``True == 1``.
    - A union is checked against each member, and any mapping matches a TypedDict
      member no matter its keys.

    Use ``require_instance`` instead to build a validator or converter for one class,
    e.g., ``validator_from_require(require_instance, bool)``. Use
    ``require_from_typed_dict`` instead when you need ``exclude`` or ``extra``.

    Args:
        form: The type the guard narrows to.

    Keyword Args:
        what: The name used in error messages (default: the name of ``form``).
        error: The exception raised for a value that doesn't fit.

    Returns:
        A guard that returns the value typed as ``form``.

    Raises:
        TypeError: If ``form`` contains anything other than classes, TypedDicts, and
            ``Literal`` types, or an alias whose value refers to a name that is not
            available at runtime.

    Examples:
        >>> from typing import Literal, TypedDict
        >>>
        >>> class Point(TypedDict):
        ...     x: int
        >>>
        >>> type Coord = Point | int | str
        >>> require_from_form(Coord)({"y": 1})
        {'y': 1}
        >>> require_from_form(Literal["a", "b"], "mode")("a")
        'a'

    """
    default_what = resolve_default(what, getattr(form, "__name__", "value"))
    leaves = tuple(gen_union_members(form))
    classes = tuple(gen_instances(leaves, type))
    shapes = tuple(cls for cls in classes if not is_typeddict(cls))
    arms = tuple(leaf for leaf in leaves if get_origin(leaf) is Literal)
    literals = tuple(chain.from_iterable(map(get_args, arms)))

    def is_member(value: object) -> bool:
        return any(type(value) is type(arg) and value == arg for arg in literals)

    _validate_form_leaves(leaves, classes, arms)

    if not classes:
        check = _build_literal_check(literals, is_member, error)
    elif len(classes) == 1 and not (shapes or literals):
        typed = require_from_typed_dict(classes[0], default_what, error=error)

        def check(value: object, what: str, /) -> object:
            return typed(require_mapping(value, what, error=error), what)

    elif len(classes) == 1 and not literals:
        cls = classes[0]

        def check(value: object, what: str, /) -> object:
            return require_instance(cls, value, what, error=error)

    else:
        check = _build_union_check(classes, shapes, literals, is_member, error)

    def require(value: object, what: str | None = None, **_) -> T:
        """Narrows ``value`` to ``form``."""
        return typing.cast("T", check(value, resolve_default(what, default_what)))  # noqa: TID251

    return require


def require_strlike(
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> str | tuple[str, ...]:
    """
    Narrows ``value`` to a ``str`` or a tuple of strs.

    Args:
        value: The value to check.

    Keyword Args:
        what: The name used in the error message.
        error: The exception raised when ``value`` is neither.

    Returns:
        ``value`` for a ``str``, else a tuple of its items.

    Raises:
        error: If ``value`` is neither a ``str`` nor an iterable of strs.

    Examples:
        >>> require_strlike("id"), require_strlike(iter(["a", "b"]))
        ('id', ('a', 'b'))
        >>> require_strlike(["a", 1], "keys")
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...keys must be a str or iterable...

    """
    if isinstance(value, str):
        result: str | tuple[str, ...] | None = value
    elif isinstance(value, Iterable):
        items = tuple(value)
        strs = tuple(gen_instances(items, str))
        result = strs if len(strs) == len(items) else None
    else:
        result = None

    if result is None:
        raise error(f"{what} must be a str or iterable of strs")

    return result


def normalize_strs(
    value: StrLike | None,
    what: str = "keys",
    *,
    type_error: type[Exception] = InvalidPipelineError,
    value_error: type[Exception] = InvalidPipelineError,
) -> tuple[str, ...]:
    """
    Normalizes ``value`` into a tuple of keys.

    A bare string is wrapped and each item of an iterable must be a non-empty string.

    Args:
        value: One key, an iterable of keys, or ``None``.

    Keyword Args:
        what: How to name the keys in an error.
        type_error: The error raised when ``value`` is not a string or iterable.
        value_error: The error raised for an empty, non-string, or duplicate key.

    Returns:
        The keys as a tuple, empty when ``value`` is ``None``.

    Raises:
        InvalidPipelineError: When ``value`` is not a string or iterable of strings; or
            a key is empty, not a string, or a duplicate (unless ``type_error``/
            ``value_error`` name other errors).

    Examples:
        >>> normalize_strs("id")
        ('id',)
        >>> normalize_strs(["a", "b"])
        ('a', 'b')
        >>> normalize_strs(None)
        ()

    """
    if value is None:
        keys: tuple[str, ...] = ()
    elif not isinstance(value, Iterable):
        raise type_error(f"{what} must be a string or iterable of strings")
    else:
        keys = (value,) if isinstance(value, str) else tuple(value)

        if not all(key and isinstance(key, str) for key in keys):
            raise value_error(f"{what} must be non-empty strings")
        elif len(set(keys)) != len(keys):
            raise value_error(f"duplicate {what} are not allowed: {keys!r}")

    return keys


def require_finite[N: float](
    value: N,
    what: str | None = "value",
    *,
    hint: str | None = None,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> N:
    """
    Requires a finite number: neither NaN nor infinite.

    Args:
        value: The number to check.

    Keyword Args:
        what: The name used in the error message.
        hint: What the error message tells the caller to do, or ``None`` for nothing.
        error: The exception raised for NaN or infinity.

    Returns:
        ``value``.

    Raises:
        error: If ``value`` is NaN or infinite.

    Examples:
        >>> require_finite(1.5)
        1.5
        >>> require_finite(float("inf"), "rate", hint="cap it")
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...rate must be finite, got inf; cap it

    """
    if isnan(value) or isinf(value):
        suffix = "" if hint is None else f"; {hint}"
        raise error(f"{what} must be finite, got {value!r}{suffix}")

    return value


def require_timeout(value: float, what: str = "timeout") -> float:
    """
    Requires ``value`` to be > 0, or ``inf`` for no timeout.

    Args:
        value: The timeout to check.

    Keyword Args:
        what: The name used in the error message (default: "timeout").

    Returns:
        ``value`` unchanged.

    Raises:
        TypeError: If ``value`` is a bool or not a number.
        ValueError: If ``value`` is 0, negative, or NaN.

    Examples:
        >>> require_timeout(2.5), require_timeout(float("inf"))
        (2.5, inf)
        >>> require_timeout(0)
        Traceback (most recent call last):
            ...
        ValueError: timeout must be positive seconds or inf, got 0
        >>> require_timeout(None)
        Traceback (most recent call last):
            ...
        TypeError: timeout must be a number, not NoneType

    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(build_type_message(what, "a number", value))
    elif isnan(value) or value <= 0:
        raise ValueError(f"{what} must be positive seconds or inf, got {value!r}")

    return value


def as_timeout(seconds: float) -> float | None:
    """
    Gets the timeout HTTP clients take (``inf`` means no timeout).

    Args:
        seconds: A timeout that ``require_timeout`` accepts.

    Returns:
        ``seconds``, or ``None`` when it is infinite.

    Examples:
        >>> from math import inf
        >>>
        >>> as_timeout(2.5)
        2.5
        >>> as_timeout(inf)

    """
    return None if isinf(seconds) else seconds


def require_arg[T](value: T | None, name: str, module: str, strict: bool = False) -> T:
    """
    Narrows a module's required keyword argument to ``T`` and raises when it is omitted.

    The argument is one that a module's ``pipe`` passes on to its ``parser`` function,
    which declares it keyword-only as ``T | None = None``. Omitting it raises this
    error. The error names the module and the argument.

    Args:
        value: The supplied argument value, or ``None`` when omitted.
        name: The argument being validated, used in the error message.
        module: The module name, used in the error message.

    Keyword Args:
        strict: Whether to also reject a present but falsy value, e.g. an empty
            ``others`` list that would publish to nobody. Use it only where a
            falsy value can never be legitimate — never on an argument for
            which ``0``, ``False`` or ``""`` is a real value (default: False).

    Returns:
        The value, narrowed to ``T``.

    Raises:
        TypeError: If ``value`` is ``None``, or is falsy under ``strict``.

    Examples:
        >>> require_arg(len, "func", "udf")
        <built-in function len>
        >>> require_arg(None, "func", "udf")
        Traceback (most recent call last):
            ...
        TypeError: the 'udf' module requires the 'func' keyword argument

        # A falsy value passes unless strict is set
        >>> require_arg([], "others", "send")
        []
        >>> require_arg([], "others", "send", strict=True)
        Traceback (most recent call last):
            ...
        TypeError: the 'send' module requires the 'others' keyword argument

    """
    if (value is None) or (strict and not value):
        raise TypeError(f"the {module!r} module requires the {name!r} keyword argument")

    return value


def require_callable_arg[F: Func[object]](value: F | None, name: str, module: str) -> F:
    """
    Requires a module's keyword argument to be given and callable.

    A callable whose truth value is false passes, since only calling it matters.

    Args:
        value: The supplied argument value, or ``None`` when omitted.
        name: The argument being validated, used in the error message.
        module: The module name, used in the error message.

    Returns:
        The value, narrowed to a callable.

    Raises:
        TypeError: If ``value`` is ``None`` or isn't callable.

    Examples:
        >>> require_callable_arg(len, "func", "udf")
        <built-in function len>
        >>> require_callable_arg(0, "func", "udf")
        Traceback (most recent call last):
            ...
        TypeError: func must be callable, not int

    """
    return require_callable(require_arg(value, name, module), name, error=TypeError)


def require_non_null[T](
    value: T | None, msg: str, *args: object, **kwargs: object
) -> T:
    """
    Requires ``value`` not to be ``None``.

    Args:
        value: The value to check.
        msg: The ``str.format`` error message template for a ``None`` value.
        args: Positional arguments that fill ``msg``.

    Keyword Args:
        kwargs: Keyword arguments that fill ``msg``.

    Returns:
        The value, narrowed to ``T``.

    Raises:
        InvalidPipelineError: If ``value`` is ``None``.

    Examples:
        >>> require_non_null(0, "unused")
        0
        >>> require_non_null(None, "{!r} has no callable", "hash")
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: Invalid pipeline: 'hash' has no callable

    """
    if value is None:
        raise InvalidPipelineError(msg.format(*args, **kwargs))

    return value


def require_conf_key[T](
    objconf: DynamicConf, key: str, module: str, strict: bool = False
) -> T:  # pyright: ignore[reportInvalidTypeVarUse]
    """
    Reads a module's required conf key and raises when the conf leaves it unset.

    Only the conf is checked. A field missing from an item is a data condition
    the module skips, not an error.

    Args:
        objconf: The parsed module configuration.
        key: The conf key that must be set.
        module: The module name, used in the error message.

    Keyword Args:
        strict: Whether to also reject a present but falsy value, e.g. a ``url``
            set to ``""``. Use it only where a falsy value can never be
            legitimate — never on a key for which ``0``, ``False`` or ``""`` is
            a real value (default: False).

    Returns:
        The value stored under ``key``.

    Raises:
        TypeError: If ``key`` is absent or ``None``, or is falsy under
            ``strict``.

    Examples:
        >>> from meza.fntools import Objectify
        >>>
        >>> require_conf_key(Objectify({"url": "x"}), "url", "csv")
        'x'
        >>> require_conf_key(Objectify({}), "url", "csv")
        Traceback (most recent call last):
            ...
        TypeError: the 'csv' module requires the 'url' conf key

        # A falsy value passes unless strict is set
        >>> require_conf_key(Objectify({"url": ""}), "url", "csv")
        ''
        >>> require_conf_key(Objectify({"url": ""}), "url", "csv", strict=True)
        Traceback (most recent call last):
            ...
        TypeError: the 'csv' module requires the 'url' conf key

    """
    value = getattr(objconf, key, None)

    if (value is None) or (strict and not value):
        raise TypeError(f"the {module!r} module requires the {key!r} conf key")

    return typing.cast("T", value)  # noqa: TID251
