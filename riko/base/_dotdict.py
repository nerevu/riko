# vim: sw=4:ts=4:expandtab
"""Provides a case-insensitive mapping with dotted-path access over literal data."""

from __future__ import annotations

import typing
from collections.abc import Iterable, Mapping, MutableMapping
from typing import TYPE_CHECKING, Self, TypeGuard, overload

from requests.structures import CaseInsensitiveDict

from ._exceptions import build_type_message
from ._funcutils import map_values
from ._guards import is_known_sequence, is_mapping
from ._iterutils import raise_translated
from ._logging import get_logger
from ._sentinels import MISSING, MissingType, is_missing_type

if TYPE_CHECKING:
    from logging import Logger

    from _typeshed import SupportsKeysAndGetItem

    from riko.types._streams import Item, StatefulItem

    from ._sentinels import StreamState

logger: Logger = get_logger(__name__)

type DotDictInput[VT] = Mapping[str, VT] | Iterable[tuple[str, VT]]

_SCALARS = (str, int, float, type(None))


def match_key(data: object, key: str) -> str | None:
    """
    Case insensitively finds the ``data`` key named by ``key``.

    Args:
        data: The mapping to look in (non-mappings will match nothing).
        key: The key to look up.

    Returns:
        The key as ``data`` stores it, or ``None`` when no key matches.

    Examples:
        >>> match_key({"Title": 1}, "TITLE")
        'Title'

    """
    if isinstance(data, DotDict):
        stored = data._store.get(key.casefold())  # pyright: ignore[reportPrivateUsage]
        matched = None if stored is None else stored[0]
    elif is_mapping(data):
        if key in data:
            matched = key
        else:
            folded = key.casefold()
            keys = (k for k in data if isinstance(k, str) and k.casefold() == folded)
            matched = next(keys, None)
    else:
        matched = None

    return matched


def _is_digits(value: str) -> bool:
    return value.isascii() and value.isdigit()


def _parse_index(path: str, count: int) -> int | None:
    """Parses the index an all-ASCII-digit ``path`` names, else ``None``."""
    digits = path.lstrip("0") or "0"
    is_digits = _is_digits(path)

    if is_digits and len(digits) <= len(str(count)) and int(digits) < count:
        index = int(digits)
    else:
        index = None

    return index


def _walk(value: object, *path: str) -> object:
    """Gets the value that ``path`` names, or ``MISSING`` when it leads nowhere."""
    found = MISSING

    if path:
        head, *rest = path
        literal = match_key(value, ".".join(path))

        if is_mapping(value):
            if literal is not None:
                found = value[literal]
            elif (matched := match_key(value, head)) is not None:
                found = _walk(value[matched], *rest)
        elif is_known_sequence(value):
            matched = (is_mapping(v) and match_key(v, head) is not None for v in value)

            if (index := _parse_index(head, len(value))) is not None:
                found = _walk(value[index], *rest)
            elif not _is_digits(head) and all(matched):
                found = _walk([_walk(v, head) for v in value], *rest)
    else:
        found = value

    return found


def _rewrite(value: object, leaf: object, *path: str) -> object:
    """
    Builds a shallow copy of ``value`` with ``leaf`` at ``path``.

    Returns:
        - ``MISSING`` when there is nothing to write or delete.
        - A copy of ``value`` with ``path`` removed if leaf is ``MISSING``.
        - A copy of ``value`` with ``path`` rewritten if ``leaf`` is an in-range index
          into a list or tuple pointed at by ``path``.
        - A copy of ``value`` otherwise

    """
    if is_known_sequence(value) and path:
        head, *rest = path

        if (index := _parse_index(head, len(value))) is None:
            msg = f"Left a sequence of {len(value)} unchanged: {head!r} is not an index"
            logger.warning(msg + " in range")
            result = MISSING
        else:
            child = _rewrite(value[index], leaf, *rest) if rest else leaf
            kept = [] if is_missing_type(child) else [child]
            items = [*value[:index], *kept, *value[index + 1 :]]
            sequence = tuple(items) if isinstance(value, tuple) else items
            result = MISSING if is_missing_type(child) and rest else sequence
    else:
        result = _rewrite_mapping(value, leaf, *path)

    return result


def _rewrite_mapping(value: object, leaf: object, *path: str) -> object:
    """Builds a shallow mapping copy of ``value`` with ``leaf`` at ``path``."""
    if isinstance(value, DotDict):
        copied: MutableMapping[str, object] = value.copy()
    elif is_mapping(value):
        copied = dict(value)
    else:
        copied = {}

    result = MISSING

    if path:
        child = leaf
        head, *rest = path
        literal = match_key(copied, ".".join(path)) if rest else None
        matched = match_key(copied, head) if literal is None else literal
        key = head if matched is None else matched

        if descends := (rest and literal is None):
            child = _rewrite(copied.get(key), leaf, *rest)

        if not is_missing_type(child):
            copied[key] = child
            result = copied
        elif matched is not None and not descends:
            del copied[key]
            result = copied

    return result


@overload
def _build_plain[K, V](value: Mapping[K, V]) -> dict[K, V]: ...
@overload
def _build_plain[V](value: list[V]) -> list[V]: ...
@overload
def _build_plain[V](value: tuple[V, ...]) -> tuple[V, ...]: ...
@overload
def _build_plain[T](value: T) -> T: ...
def _build_plain(value: object) -> object:
    """Builds a plain copy of nested mappings and sequences."""
    if isinstance(value, _SCALARS):
        plain = value
    elif isinstance(value, DotDict):
        plain = value.asdict()
    elif is_mapping(value):
        plain = map_values(_build_plain, value)
    elif isinstance(value, tuple):
        plain = tuple(_build_plain(v) for v in value)
    elif isinstance(value, list):
        plain = [_build_plain(v) for v in value]
    else:
        plain = value

    return plain


class DotDict[VT](CaseInsensitiveDict[VT]):
    """
    A case-insensitive mapping that also reads, sets, and deletes dotted paths.

    - ``d[key]``, ``get``, ``in``, ``set``, and ``delete`` use the exact key if it is
      stored, else follow the dotted path.
    - Item assignment, ``del``, ``pop``, ``update``, ``|``, and the constructor always
      use the key literally.
    - ``set`` and ``delete`` copy each mapping they write through.

    Examples:
        >>> r = DotDict({"a.b": 1, "a": {"b": 2, "c": 3}})
        >>> r["a.b"]
        1
        >>> r.get("a.c")
        3
        >>> r = DotDict()
        >>> r.set("author.name", "bar")
        >>> r.asdict()
        {'author': {'name': 'bar'}}
        >>> r["author.uri"] = "x.com"
        >>> list(r)
        ['author', 'author.uri']
        >>> r = DotDict({"Straße": 1})
        >>> r["STRASSE"]
        1
        >>> list(r)
        ['Straße']

    """

    _store: dict[str, tuple[str, VT]]

    def __init__(
        self, data: DotDictInput[VT] | Item | None = None, **kwargs: VT
    ) -> None:
        # requests types _store as OrderedDict, and Item values are wider than VT.
        self._store = self._build_store(data, **kwargs)  # pyright: ignore[reportIncompatibleVariableOverride, reportArgumentType]

    @classmethod
    def is_self[V](cls, value: Mapping[str, V]) -> TypeGuard[DotDict[V]]:
        return isinstance(value, DotDict)

    @overload
    @classmethod
    def dictize(cls, value: StatefulItem) -> DotDict[StreamState]: ...
    @overload
    @classmethod
    def dictize[V](cls, value: Mapping[str, V]) -> DotDict[V]: ...
    @overload
    @classmethod
    def dictize[V](cls, value: V) -> V: ...
    @classmethod
    def dictize(cls, value: object) -> object:
        """
        Builds a ``DotDict`` from a mapping.

        Non-mappings pass through unchanged.

        Examples:
            >>> DotDict.dictize({"a": 1})
            {'a': 1}
            >>> DotDict.dictize("text")
            'text'

        """
        if isinstance(value, DotDict) or not is_mapping(value):
            result = value
        else:
            result = DotDict[object](value)

        return result

    def _lookup(self, key: object) -> VT | MissingType:
        """Gets the value stored under ``key``, else the value its path names."""
        if not isinstance(key, str):
            value = MISSING
        elif (stored := self._store.get(key.casefold())) is not None:
            value = stored[1]
        elif "." in key:
            value = typing.cast("VT | MissingType", _walk(self, *key.split(".")))  # noqa: TID251
        else:
            value = MISSING

        return value

    def __getitem__(self, key: str) -> VT:
        if is_missing_type(value := self._lookup(key)):
            raise KeyError(key)

        return value

    def __contains__(self, key: object) -> bool:
        """
        Checks whether a key or dotted path names a value.

        Examples:
            >>> r = DotDict({"A": {"content": "value"}})
            >>> "a.content" in r
            True
            >>> 5 in r
            False

        """
        return not is_missing_type(self._lookup(key))

    @overload
    def get(self, key: str, default: None = None) -> VT | None: ...
    @overload
    def get[D](self, key: str, default: VT | D) -> VT | D: ...
    def get[D](self, key: str, default: D | None = None) -> VT | D | None:
        """
        Gets the value stored under ``key``, else the value its dotted path names.

        Examples:
            >>> r = DotDict({"stanzas": {"verses": ["verse1", "verse2"]}})
            >>> r.get("STANZAS.verses.1")
            'verse2'
            >>> r.get("stanzas.lines", "none")
            'none'

        """
        value = self._lookup(key)
        return default if is_missing_type(value) else value

    def __setitem__(self, key: str, value: VT) -> None:
        self._store[key.casefold()] = (key, value)

    def __delitem__(self, key: str) -> None:
        if self._store.pop(key.casefold(), None) is None:
            raise KeyError(key)

    @overload
    def pop(self, key: str) -> VT: ...
    @overload
    def pop(self, key: str, default: VT) -> VT: ...
    @overload
    def pop[D](self, key: str, default: D) -> VT | D: ...
    def pop[D](self, key: str, default: D | MissingType = MISSING) -> VT | D:
        """
        Removes the key ``key`` and returns its value, never following a path.

        Examples:
            >>> r = DotDict({"a": {"b": 1}})
            >>> r.pop("a.b", "none")
            'none'
            >>> r.pop("A")
            {'b': 1}

        """
        stored = self._store.pop(key.casefold(), None)

        if stored is not None:
            value = stored[1]
        elif is_missing_type(default):
            raise KeyError(key)
        else:
            value = default

        return value

    def update(
        self,
        data: SupportsKeysAndGetItem[str, VT] | Iterable[tuple[str, VT]] | None = None,
        /,
        **kwargs: VT,
    ) -> None:
        """
        Updates the ``DotDict`` with literal keys.

        Examples:
            >>> r = DotDict({"author": "bar"})
            >>> r.update({"author.name": "baz"}, title="foo")
            >>> list(r)
            ['author', 'author.name', 'title']
            >>> r.update([("Link", "url")])
            >>> r["link"]
            'url'

        """
        self._store.update(self._build_store(data, **kwargs))

    def _build_store(
        self,
        data: DotDictInput[VT] | SupportsKeysAndGetItem[str, VT] | None,
        **kwargs: VT,
    ) -> dict[str, tuple[str, VT]]:
        """Builds a literal-keyed store from a mapping, keys object, or pairs."""
        store: dict[str, tuple[str, VT]]

        try:
            if data is None:
                store = {}
            elif type(data) is dict:
                store = {k.casefold(): (k, v) for k, v in data.items()}
            elif isinstance(data, DotDict):
                store = data._store.copy()
            elif is_mapping(data):
                store = {k.casefold(): (k, v) for k, v in data.items()}
            elif isinstance(data, Iterable):
                store = {k.casefold(): (k, v) for k, v in data}
            else:
                store = {k.casefold(): (k, data[k]) for k in data.keys()}  # noqa: SIM118
        except AttributeError as cause:
            msg = build_type_message("DotDict keys", "str", cause.obj)
            error = TypeError(msg) if cause.name == "casefold" else None
            raise_translated(error, cause)

        if kwargs:
            store.update({k.casefold(): (k, v) for k, v in kwargs.items()})

        return store

    def __or__[T](self, other: SupportsKeysAndGetItem[str, T]) -> DotDict[VT | T]:
        """
        Merges itself with another mapping.

        Examples:
            >>> DotDict({"key": "bar"}) | {"KEY": "baz"}
            {'KEY': 'baz'}

        """
        merged: DotDict[VT | T] = DotDict(self)
        merged.update(other)
        return merged

    def __eq__(self, other: object) -> bool:
        """
        Compares top-level keys case insensitively with another mapping.

        Examples:
            >>> DotDict({"Title": 1}) == {"title": 1}
            True

        """
        if is_mapping(other):
            mine = {folded: v for folded, (_, v) in self._store.items()}
            fold = lambda k: k.casefold() if isinstance(k, str) else k
            result = mine == {fold(k): v for k, v in other.items()}
        else:
            result = NotImplemented

        return result

    @classmethod
    def from_paths(cls, pairs: Iterable[tuple[str, VT]]) -> Self:
        """
        Builds a ``DotDict`` by setting each path in order, so later pairs win.

        Examples:
            >>> DotDict.from_paths([("a.b", 1), ("a.c", 2)]).asdict()
            {'a': {'b': 1, 'c': 2}}

        """
        built = cls()

        for path, value in pairs:
            built.set(path, value)

        return built

    def copy(self) -> Self:
        return type(self)(self)

    def _write(self, path: str, value: VT | MissingType) -> None:
        """Sets or deletes the key ``path`` (literal takes precedence over dotted)."""
        try:
            folded = path.casefold()
        except AttributeError as cause:
            msg = build_type_message("DotDict paths", "str", cause.obj)
            raise TypeError(msg) from cause

        if folded in self._store or "." not in path:
            if is_missing_type(value):
                self._store.pop(folded, None)
            else:
                key, _ = self._store.get(folded, (path, None))
                self._store[folded] = (key, value)
        else:
            head, *rest = path.split(".")
            key, current = self._store.get(head.casefold(), (head, None))

            if not is_missing_type(rewritten := _rewrite(current, value, *rest)):
                self._store[head.casefold()] = (key, typing.cast("VT", rewritten))  # noqa: TID251

    def set(self, path: str, value: VT) -> None:
        """
        Sets ``value`` at key ``path`` (literal ``path`` takes precedence over dotted).

        An all-digit ``path`` that indexes a list or tuple sets the value in that
        sequence. Any other ``path`` that meets a list or tuple, e.g., one out of range,
        warns and leaves it unchanged. Any other non-mapping met along the path is
        replaced by a new mapping.

        Examples:
            >>> r = DotDict({"Author": {"Name": "bar"}})
            >>> r.set("author.name", "baz")
            >>> r.asdict()
            {'Author': {'Name': 'baz'}}
            >>> r = DotDict({"rows": [{"name": "Alice"}, {"name": "Bob"}]})
            >>> r.set("rows.0.name", "Carol")
            >>> r.asdict()
            {'rows': [{'name': 'Carol'}, {'name': 'Bob'}]}

        """
        self._write(path, value)

    def delete(self, path: str) -> None:
        """
        Deletes the key ``path`` (literal ``path`` takes precedence over dotted).

        An all-digit ``path`` that indexes a list or tuple deletes from that sequence:
        the element itself when ``path`` ends the path, else the value inside it. Any
        other ``path`` that meets a list or tuple, e.g., one out of range, warns and
        leaves it unchanged.

        Examples:
            >>> r = DotDict({"author": {"name": "bar", "url": "x.com"}})
            >>> r.delete("AUTHOR.NAME")
            >>> r.asdict()
            {'author': {'url': 'x.com'}}

        """
        self._write(path, MISSING)

    def asdict(self) -> dict[str, VT]:
        """
        Builds a plain ``dict`` copy that follows nested mappings and sequences.

        Examples:
            >>> DotDict({"A": [DotDict({"B": 1})], "C": (DotDict({"D": 2}),)}).asdict()
            {'A': [{'B': 1}], 'C': ({'D': 2},)}

        """
        return {k: _build_plain(v) for k, v in self._store.values()}
