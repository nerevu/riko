# vim: sw=4:ts=4:expandtab
"""Provides type guard functions over generic shapes."""

from __future__ import annotations

from collections.abc import (
    AsyncIterable,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import is_dataclass
from functools import lru_cache, partial
from inspect import (
    Parameter,
    Signature,
    getattr_static,
    getmembers_static,
    isawaitable,
    iscoroutine,
    iscoroutinefunction,
    isfunction,
    signature,
)
from itertools import filterfalse, repeat
from operator import contains
from types import MemberDescriptorType, MethodDescriptorType, MethodType, NoneType
from typing import TYPE_CHECKING, Protocol, TypeGuard, overload, runtime_checkable

import attrs
from requests.structures import CaseInsensitiveDict
from typing_extensions import TypeIs, TypeVar

from ._config import as_maxsize, settings
from ._exceptions import InvalidPipelineError
from ._sentinels import MISSING
from ._typing import PrimitiveValueType

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from riko.types._streams import AnyIterable
    from riko.types._wrappers import AsyncFunc, Func
    from riko.types.modules import Conf

# Python 3.13: `def is_mapping[K = str, V = object](...)` replaces these TypeVars
_KT = TypeVar("_KT", default=str)
_VT = TypeVar("_VT", default=object)

_NON_MAPPING_TYPES = frozenset(
    (str, bytes, int, float, bool, list, tuple, set, frozenset, NoneType)
)
ASYNC_CLEANUP_MSG = (
    "an async resource cleanup runs under `for` only for a value an async factory "
    "produced. Make the factory async, or iterate with `async for`"
)
ASYNC_CLOSE_MSG = (
    "a value whose only close is async cannot be closed under `for`; produce it "
    "with an async resource factory or lifecycle, or iterate with `async for`"
)


def _protocol_signature(method: Func[object]) -> Signature:
    sig = signature(method)
    params = list(sig.parameters.values())

    if not params or params[0].name != "self":
        raise TypeError("protocol methods must be instance methods")

    params = params[1:]
    msg = "protocol methods may only use positional-or-keyword parameters"

    for param in params:
        if param.kind is not Parameter.POSITIONAL_OR_KEYWORD:
            raise TypeError(msg)

    return sig.replace(parameters=params)


def _signature_compatible(expected: Signature, actual: Signature) -> bool:
    params = list(expected.parameters.values())
    required = sum(param.default is Parameter.empty for param in params)

    try:
        # Smallest positional call promised by the protocol.
        actual.bind(*([MISSING] * required))

        # Largest positional call promised by the protocol.
        actual.bind(*([MISSING] * len(params)))
    except TypeError:
        result = False
    else:
        result = True

    return result


def _is_public_function(value: object) -> bool:
    return isfunction(value) and not value.__name__.startswith("_")


@lru_cache(maxsize=as_maxsize(settings.strict_check_cache_size))
def _get_protocol_members(protocol: type) -> tuple[tuple[str, Func[object]], ...]:
    return tuple(getmembers_static(protocol, _is_public_function))


@lru_cache(maxsize=as_maxsize(settings.strict_check_cache_size))
def _is_type_bound_static(cls: type, *names: str) -> bool:
    """Whether ``cls`` has no ``__getattr__`` and none of ``names`` is a slot."""
    get_cls_attr_static = partial(getattr_static, cls)
    static_attrs = map(get_cls_attr_static, names, repeat(None))
    has_static = map(isinstance, static_attrs, repeat(MemberDescriptorType))
    return not (get_cls_attr_static("__getattr__", None) is not None or any(has_static))


def is_type_bound(obj: object, *names: str) -> bool:
    """
    Whether ``obj``'s methods named ``names`` come from its type alone.

    That holds when the instance has no ``__dict__``, its type has no ``__getattr__``,
    and none of the names is a slot. It means no instance can add or replace them.
    """
    return not hasattr(obj, "__dict__") and _is_type_bound_static(type(obj), *names)


def _is_statically_absent(obj: object, name: str) -> bool:
    """
    Whether neither ``obj``'s type nor its instance ``__dict__`` defines ``name``.

    A class is never reported absent since its attributes also come from its own MRO.
    Mirrors ``getattr_static``, which runtime protocol checks use. An absent member can
    never match a protocol.
    """
    try:
        instance = object.__getattribute__(obj, "__dict__")  # noqa: PLC2801
    except AttributeError:
        instance = {}

    defined = map(vars, type(obj).__mro__)
    in_type = any(map(contains, defined, repeat(name)))
    return not (isinstance(obj, type) or in_type or name in instance)


def _check_strict(
    is_member: bool, protocol: type, get_method: Callable[[str], object], *methods: str
) -> bool:
    available, selected = _get_instance_methods(protocol, *methods)
    match = False

    if is_member:
        for name, member in available:
            if selected and name not in selected:
                continue

            method = get_method(name)

            if not callable(method):
                break

            try:
                actual = signature(method)
            except (TypeError, ValueError):
                continue

            expected = _protocol_signature(member)

            if not _signature_compatible(expected, actual):
                break
        else:
            match = True

    return match


def _get_instance_methods(
    protocol: type, *methods: str
) -> tuple[Iterator[tuple[str, Func[object]]], set[str]]:
    """Gets the protocol's instance methods and the selected names, checking both."""
    available = _get_protocol_members(protocol)
    available_names = {name for name, _ in available}
    selected = set(methods)

    if selected and (unknown := selected - available_names):
        unknown_names = ", ".join(sorted(unknown))
        raise TypeError(f"{protocol.__name__} has unknown method(s): {unknown_names}")

    def isnt_instance_method(pair: tuple[str, Func[object]]) -> bool:
        return isinstance(pair[1], (staticmethod, classmethod))

    for name, _ in filter(isnt_instance_method, available):
        if not selected or name in selected:
            raise TypeError(f"{protocol.__name__}.{name} must be an instance method")

    return filterfalse(isnt_instance_method, available), selected


def _check_strict_protocol(obj: object, protocol: type, *methods: str) -> bool:
    get_method = partial(getattr, obj)
    return _check_strict(isinstance(obj, protocol), protocol, get_method, *methods)


@lru_cache(maxsize=as_maxsize(settings.strict_check_cache_size))
def _check_strict_type(cls: type, protocol: type, *methods: str) -> bool:
    """Checks ``cls``'s methods as an instance of ``cls`` would see them."""

    def get_method(name: str) -> object:
        attr = getattr(cls, name, None)
        static = getattr_static(cls, name, None)

        if isfunction(attr) and isfunction(static):
            method: object = MethodType(attr, MISSING)
        elif isinstance(static, MethodDescriptorType):
            method = MethodType(static, MISSING)
        else:
            method = attr

        return method

    return _check_strict(issubclass(cls, protocol), protocol, get_method, *methods)


def isinstance_strict[P](obj: object, protocol: type[P], *methods: str) -> TypeIs[P]:
    """
    Checks runtime protocol membership and method call compatibility.

    A built-in method is compared as its instances see it. One whose signature
    ``inspect`` cannot read counts as compatible.
    """
    names = tuple(name for name, _ in _get_protocol_members(protocol))
    by_type = not getattr(protocol, "__non_callable_proto_members__", None)

    if by_type and is_type_bound(obj, *names):
        match = _check_strict_type(type(obj), protocol, *methods)
    elif any(map(_is_statically_absent, repeat(obj), names)):
        match = False
    else:
        match = _check_strict_protocol(obj, protocol, *methods)

    return match


def is_mapping(val: Mapping[_KT, _VT] | object) -> TypeIs[Mapping[_KT, _VT]]:
    return isinstance(val, dict) or (
        type(val) not in _NON_MAPPING_TYPES
        and isinstance(val, (CaseInsensitiveDict, Mapping))
    )


def is_dataclass_inst(value: object) -> TypeIs[DataclassInstance]:
    return is_dataclass(value) and not isinstance(value, type)


def is_attrs_inst(value: object) -> TypeIs[attrs.AttrsInstance]:
    return attrs.has(type(value)) and not is_mapping(value)


def is_subclass[T](candidate: object, cls: type[T]) -> TypeIs[type[T]]:
    return isinstance(candidate, type) and issubclass(candidate, cls)


def build_type_message(what: str | None, expected: str, value: object) -> str:
    """
    Builds the message for a ``value`` whose type ``what`` does not allow.

    Args:
        what: The name of what ``value`` is.
        expected: What ``what`` must be, e.g., ``"a mapping"``.
        value: The value of the wrong type.

    Returns:
        Message naming the type of ``value``.

    Examples:
        >>> build_type_message("conf", "a mapping", 1)
        'conf must be a mapping, not int'

    """
    return f"{what} must be {expected}, not {type(value).__name__}"


@overload
def require_mapping(
    value: Conf | None,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Conf: ...
@overload
def require_mapping[K, V](
    value: Mapping[K, V] | object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Mapping[K, V]: ...
def require_mapping[K, V](
    value: Mapping[K, V] | object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Mapping[K, V]:
    """Narrows a value to a mapping or raises ``error`` as malformed structure."""
    if not is_mapping(value):
        raise error(build_type_message(what, "a mapping", value))

    return value


def is_known_sequence(
    val: list[_VT] | tuple[_VT, ...] | object,
) -> TypeIs[list[_VT] | tuple[_VT, ...]]:
    return isinstance(val, (list, tuple))


@overload
def is_listlike[T](value: Iterable[T] | None) -> TypeGuard[Iterable[T]]: ...
@overload
def is_listlike[T](value: Iterable[T] | T) -> TypeGuard[Iterable[T]]: ...
def is_listlike(value: object) -> bool:
    """
    Reports whether a value is listlike (a multi-item iterable).

    A listlike value is any iterable that is not a mapping, primitive, or ``None``.

    Args:
        value: The object to classify.

    Returns:
        True when ``value`` maps over items, False when it is one item.

    Examples:
        >>> is_listlike([1, 2])
        True
        >>> is_listlike((1, 2))
        True
        >>> is_listlike(iter([1, 2]))
        True
        >>> is_listlike(range(3))
        True
        >>> is_listlike({"a": 1})
        False
        >>> is_listlike("ab")
        False
        >>> is_listlike(0)
        False
        >>> is_listlike(None)
        False

    """
    return not (
        value is None
        or isinstance(
            value, (PrimitiveValueType, bytes, dict, CaseInsensitiveDict, Mapping)
        )
    ) and isinstance(value, Iterable)


def is_sequence(val: object) -> TypeIs[Sequence[object]]:
    return is_known_sequence(val) or (
        not isinstance(val, (int, float)) and isinstance(val, Sequence)
    )


@overload
def require_listlike[T](
    value: Iterable[T], what: str, *, error: type[Exception] = ..., **_: object
) -> Iterable[T]: ...
@overload
def require_listlike(
    value: object, what: str, *, error: type[Exception] = ..., **_: object
) -> Iterable[object]: ...
def require_listlike(
    value: object, what: str, *, error: type[Exception] = InvalidPipelineError, **_
) -> Iterable[object]:
    """Narrows a value to a non-string iterable or raises ``error``."""
    if not is_listlike(value):
        raise error(f"{what} must be a list")

    return value


def require_sequence(
    value: _VT,
    what: str | Callable[[_VT], str],
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> Sequence[object]:
    """Narrows a value to a Sequence or raises ``error``."""
    if not is_sequence(value):
        msg = what(value) if callable(what) else what
        raise error(f"{msg} must be a Sequence")

    return value


@overload
def is_streamlike[T](value: AnyIterable[T] | None) -> TypeGuard[AnyIterable[T]]: ...
@overload
def is_streamlike[T](value: AnyIterable[T] | T) -> TypeGuard[AnyIterable[T]]: ...
def is_streamlike(value: object) -> bool:
    """
    Reports whether a value represents a sync or async stream of values.

    A streamlike value is listlike or any async iterable. Mappings, primitives, and
    ``None`` are one item.

    Args:
        value: The object to classify.

    Returns:
        True when ``value`` streams values (sync or async), False when it is one value.

    Examples:
        >>> async def agen():
        ...     yield 1
        >>>
        >>> is_streamlike(agen())
        True
        >>> is_streamlike([1, 2])
        True
        >>> is_streamlike({"a": 1})
        False
        >>> is_streamlike("ab")
        False

    """
    return is_listlike(value) or isinstance(value, AsyncIterable)


@overload
def is_async_callable[T](val: Func[T | Awaitable[T]]) -> TypeGuard[AsyncFunc[T]]: ...
@overload
def is_async_callable(val: object) -> TypeGuard[AsyncFunc[object]]: ...
def is_async_callable(val: object) -> bool:
    """
    Reports whether ``val`` is a callable that returns a coroutine.

    A ``functools.partial`` is judged by the callable it wraps.

    Args:
        val: The value to classify.

    Returns:
        True when calling ``val`` must be awaited, False otherwise.

    Examples:
        >>> from functools import partial
        >>>
        >>> async def fetch(url):
        ...     return url
        >>>
        >>> read = lambda url: url
        >>> is_async_callable(fetch), is_async_callable(read)
        (True, False)
        >>> is_async_callable(partial(fetch, "a"))
        True

    """
    func = val

    while isinstance(func, partial):
        func = func.func

    if callable(func):
        result = iscoroutinefunction(func) or iscoroutinefunction(type(func).__call__)
    else:
        result = False

    return result


def is_awaitable[T](value: T | Awaitable[T]) -> TypeIs[Awaitable[T]]:
    """
    Reports whether ``value`` is awaitable.

    Args:
        value: A value or an awaitable that resolves to one.

    Returns:
        Whether ``value`` must be awaited to get its result.

    Examples:
        >>> async def answer():
        ...     return 42
        >>>
        >>> coro = answer()
        >>> is_awaitable(coro), is_awaitable(42)
        (True, False)
        >>> coro.close()

    """
    return isawaitable(value)


@overload
def is_sync_callable[T](val: Func[T] | None) -> TypeGuard[Func[T]]: ...
@overload
def is_sync_callable(val: object) -> TypeGuard[Func[object]]: ...
def is_sync_callable(val: object) -> bool:
    return callable(val) and not is_async_callable(val)


@overload
def is_callable[T](val: Func[T] | None) -> TypeGuard[Func[T]]: ...
@overload
def is_callable(val: object) -> TypeGuard[Func[object]]: ...
def is_callable(val: object) -> bool:
    return callable(val)


def require_value[T](result: T | Awaitable[T], msg: str) -> T:
    """
    Requires ``result`` not to be awaitable.

    A rejected coroutine is closed before the error is raised. It is never left
    unawaited.

    Args:
        result: The call's result.
        msg: The error message for an awaitable result.

    Returns:
        ``result``.

    Raises:
        InvalidPipelineError: If ``result`` is awaitable.

    Examples:
        >>> async def coro():
        ...     return 3
        >>>
        >>> require_value(3, "unused")
        3
        >>> require_value(coro(), "use `async for`")
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: Invalid pipeline: use `async for`

    """
    if is_awaitable(result):
        if iscoroutine(result):
            result.close()

        raise InvalidPipelineError(msg)

    return result


@runtime_checkable
class SyncClosable(Protocol):
    def close(self) -> object | None: ...


@runtime_checkable
class AsyncClosable(Protocol):
    async def aclose(self) -> object | None: ...


@lru_cache(maxsize=as_maxsize(settings.strict_check_cache_size))
def _has_async_close(cls: type) -> bool:
    """Whether instances of ``cls`` close asynchronously through their type."""
    return is_async_callable(getattr(cls, "close", None))


def _is_async_close(close: object, source: object) -> TypeGuard[AsyncFunc[object]]:
    """Whether ``source``'s ``close`` is async."""
    if is_type_bound(source, "close"):
        result = _has_async_close(type(source))
    else:
        result = is_async_callable(close)

    return result


def get_sync_closer(value: object) -> Func[object] | None:
    """
    Gets the method that closes ``value`` without an event loop.

    An async def ``close`` is rejected.

    Args:
        value: The value to inspect.

    Returns:
        The value's synchronous ``close``, or ``None`` when it has none.

    Examples:
        >>> from io import StringIO
        >>>
        >>> f = StringIO()
        >>> get_sync_closer(f)()
        >>> f.closed, get_sync_closer(1)
        (True, None)

    """
    closer = None
    is_sync_closable = isinstance_strict(value, SyncClosable)

    if is_sync_closable and not _is_async_close(value.close, value):
        closer = value.close

    return closer


def get_async_closer(value: object) -> AsyncFunc[object] | None:
    """
    Gets the method that closes ``value`` on an event loop.

    ``aclose`` is preferred over an async def ``close``.

    Args:
        value: The value to inspect.

    Returns:
        The value's ``aclose`` or async ``close``, or ``None`` when it has neither.

    Examples:
        >>> class Client:
        ...     async def close(self):
        ...         pass
        >>>
        >>> get_async_closer(Client()).__name__, get_async_closer(1)
        ('close', None)

    """
    closer = None

    if isinstance_strict(value, AsyncClosable):
        closer = value.aclose
    elif isinstance_strict(value, SyncClosable) and _is_async_close(value.close, value):
        closer = value.close

    return closer
