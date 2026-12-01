# vim: sw=4:ts=4:expandtab
"""Provides a class for creating case insensitive dicts with dot notation access."""

from __future__ import annotations

import typing
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from datetime import date
from decimal import Decimal
from functools import reduce
from typing import TYPE_CHECKING, Self, TypeGuard, TypeVar, overload

from requests.structures import CaseInsensitiveDict

from riko.base._exceptions import InvalidPipelineError
from riko.base._guards import (
    is_known_sequence,
    is_mapping,
    is_mapping_seq,
    is_value_seq,
)
from riko.base._logging import get_logger
from riko.base._sentinels import Sentinel, SentinelValue, StreamState, is_sentinel
from riko.base._strutils import replacer
from riko.coercion._objectify import Objectify
from riko.coercion.cast import cast_value, resolve_cast_type
from riko.types._enums import CastType
from riko.types.modules import is_type_value

if TYPE_CHECKING:
    from logging import Logger

    from _typeshed import SupportsKeysAndGetItem

    from riko.types._scalars import BasicValue, PrimitiveValue
    from riko.types._streams import Item, ItemOrValue, StatefulItem, Stream
    from riko.types._values import RikoList
    from riko.types.modules import ConfArg

logger: Logger = get_logger(__name__)

type Data[VT] = Iterable[tuple[str, VT]]
type DotDictInput[VT] = Data[VT] | Item
type SubkeyRef = Mapping[str, str]
type Key = str | SubkeyRef

TV_KEYS = ("type", "value")
PASSTHROUGH_TYPES = (str, int, float, date, Decimal, Objectify)
D = TypeVar("D")


def parse_key(key: Key | None = None) -> list[str]:
    if isinstance(key, str):
        if "." in key:
            keys = key.rstrip(".").split(".")
        else:
            keys = [key] if key else []
    elif key and (subkey := key.get("subkey")):
        keys = [subkey]
    else:
        keys = []

    return keys


def parse_item_key(key: Key | None = None) -> list[str]:
    """
    Parses an item key into its path, reading ``""`` as the literal empty key.

    Examples:
        >>> parse_item_key("")
        ['']
        >>> parse_item_key("a.b")
        ['a', 'b']

    """
    return [""] if key == "" else parse_key(key)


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
    if isinstance(data, CaseInsensitiveDict):
        stored = data._store.get(key.lower())  # pyright: ignore[reportPrivateUsage]
        matched = None if stored is None else stored[0]
    elif is_mapping(data):
        if key in data:
            matched = key
        else:
            lowered = key.lower()
            keys = (k for k in data if k.lower() == lowered)
            matched = next(keys, None)
    else:
        matched = None

    return matched


def raw_get[VT](data: Mapping[str, VT], key: str) -> VT:
    if isinstance(data, CaseInsensitiveDict):
        value = CaseInsensitiveDict.__getitem__(data, key)  # noqa: PLC2801
    else:
        value = data[key]

    return value


def raw_set[VT](data: MutableMapping[str, VT], key: str, value: VT) -> None:
    if isinstance(data, CaseInsensitiveDict):
        CaseInsensitiveDict.__setitem__(data, key, value)  # noqa: PLC2801
    else:
        data[key] = value


def detach_nested[VT](data: MutableMapping[str, VT], key: str) -> VT | None:
    """Replaces the mapping at ``key`` with a copy, so writes stay off the source."""
    value = raw_get(data, key)

    if isinstance(value, CaseInsensitiveDict):
        copied = value.copy()
    elif is_mapping(value):
        copied = dict(value)
    else:
        copied = None

    if copied is not None:
        raw_set(data, key, typing.cast("VT", copied))  # noqa: TID251

    return typing.cast("VT | None", copied)  # noqa: TID251


@overload
def resolve_sentinel(  # pyright: ignore[reportOverlappingOverload]
    value: ConfArg, default: object | None = ...
) -> PrimitiveValue: ...
@overload
def resolve_sentinel[D](
    value: Sentinel, default: D | None = ..., **kwargs: object
) -> Item | D | None: ...
@overload
def resolve_sentinel[D, VT](
    value: Mapping[str, VT],
    default: D | None = ...,  # pyright: ignore[reportInvalidTypeVarUse]
    **kwargs: VT,
) -> dict[str, VT]: ...
def resolve_sentinel[D, VT](
    value: Sentinel | Mapping[str, VT], default: D | None = None, **kwargs: VT
) -> Item | D | dict[str, VT] | PrimitiveValue:
    if is_sentinel(value, **kwargs):
        key = replacer(value[SentinelValue], "")

        if stream := kwargs.get(key):
            stream = typing.cast("Stream", stream)  # noqa: TID251
            parsed = next(stream, default)
        else:
            parsed = default
    elif is_type_value(value):
        if is_mapping(parsed := value["value"]):
            msg = f"unresolved input reference {dict(parsed)!r}: run it in a workflow "
            raise InvalidPipelineError(msg + "that gives the input a schema")

        if (
            not (type_ := value.get("type"))
            or (type_ == CastType.TEXT)
            and isinstance(parsed, str)
        ):
            pass
        elif type_ == CastType.LOCATION:
            logger.warning(f"Location type not supported! Not casting {parsed=}.")
        elif type_ != "module":
            parsed = cast_value(parsed, resolve_cast_type(type_))
    else:
        _parsed = {}

        for k, v in value.items():
            _parsed[k] = resolve_sentinel(v, v, **kwargs) if is_mapping(v) else v

        parsed = typing.cast("dict[str, VT]", _parsed)  # noqa: TID251

    return parsed


def gen_map_items[VT](
    *keys: str, data: Mapping[str, VT], **kwargs: VT
) -> Iterator[tuple[str, VT | None]]:
    dd = data if DotDict.is_self(data) else DotDict(data)

    for key in keys:
        value = dd.get(key, **kwargs)
        v = next(gen_dict(value, default_key=None))
        yield (key.lower(), v)


def gen_dotdict_items[VT](
    *keys: str, data: DotDict[VT]
) -> Iterator[tuple[str, VT | None]]:
    for key in keys:
        if key in data:
            value = raw_get(data, key)
            v = next(gen_dict(value, default_key=None))
        else:
            v = None

        yield (key.lower(), v)


@overload
def gen_dict[VT](
    data: DotDict[VT] | Mapping[str, VT],
    key: Key | None = ...,
    default_key: str = ...,
    **kwargs: VT,
) -> Iterator[tuple[str, VT | None]]: ...
@overload
def gen_dict[VT](
    data: DotDict[VT] | Mapping[str, VT], key: Key, default_key: None, **kwargs: VT
) -> Iterator[dict[str, VT | None]]: ...
@overload
def gen_dict[VT](
    data: list[VT] | tuple[VT, ...],
    key: Key | None = ...,
    default_key: str = ...,
    **kwargs: VT,
) -> Iterator[dict[str, VT | None]]: ...
@overload
def gen_dict[VT](
    data: list[VT | None] | tuple[VT, ...],
    key: Key | None = ...,
    *,
    default_key: None,
    **kwargs: VT,
) -> Iterator[list[VT | None]]: ...
@overload
def gen_dict[VT](
    data: VT, key: Key | None = ..., default_key: str = ...
) -> Iterator[tuple[str, VT | None]]: ...
@overload
def gen_dict[VT](
    data: Sentinel | ConfArg, key: Key | None = ..., *, default_key: None, **kwargs: VT
) -> Iterator[VT | None]: ...
@overload
def gen_dict[VT](
    data: VT, key: Key | None = ..., *, default_key: None, **kwargs: VT
) -> Iterator[VT | None]: ...
def gen_dict(
    data: object,
    key: Key | None = None,
    default_key: str | None = "self",
    **kwargs: object,
) -> Iterator[object]:
    """
    Generates a data tuple.

    Examples:
        >>> dict(gen_dict('bar'))
        {'self': 'bar'}
        >>> dict(gen_dict('bar', default_key='value'))
        {'value': 'bar'}

    """
    keys = parse_key(key) if key else []

    if not key and is_mapping(data):
        if DotDict.is_self(data) and not kwargs:
            data = resolve_sentinel(data, default=data)
        else:
            data = DotDict(data).get(**kwargs)

    if is_mapping(data):
        keys = keys or data.keys()

        if DotDict.is_self(data) and not kwargs:
            items = gen_dotdict_items(*keys, data=data)
        else:
            items = gen_map_items(*keys, data=data, **kwargs)

        if default_key:
            yield from items
        else:
            yield dict(items)
    elif is_known_sequence(data) and default_key:
        yield from (dict(gen_dict(d, default_key=default_key)) for d in data)
    elif is_known_sequence(data):
        yield [next(gen_dict(d, default_key=None)) for d in data]
    elif default_key:
        yield (default_key, data)
    else:
        yield data


def _resolve_absent_key(
    value: Mapping[str, object], key: str, default: object | None, **kwargs: object
) -> object:
    """Resolves a key missing from a mapping through its sentinel, else the default."""
    parsed = default

    if is_sentinel(value, **kwargs):
        parsed = resolve_sentinel(value, default=default, **kwargs)

        if is_mapping(parsed) and key in parsed:
            parsed = parsed[key]
        elif key:
            parsed = default

    return parsed


class DotDict[VT](CaseInsensitiveDict[VT]):
    """
    A dictionary whose keys can be accessed using dot notation.

    Examples:
        >>> r = DotDict({'a': {'content': 'value'}})
        >>> r.get('a')
        {'content': 'value'}
        >>> r.get('a.content')
        'value'
        >>> r.get('b.content')
        >>> r['a.content']
        'value'
        >>> param = {
        ...     "value": {"type": "text", "value": "foo"},
        ...     "key": {"type": "text", "value": "q"},
        ... }
        >>> r = DotDict({"param": param})
        >>> r.get('param')
        {'value': 'foo', 'key': 'q'}
        >>> r.asdict()
        {'param': {'value': 'foo', 'key': 'q'}}
        >>> DotDict({"title": "baz"}).get({"subkey": "title"})
        'baz'
        >>> r = DotDict({'KEY': 'bar'})
        >>> 'key' in r
        True
        >>> r.get('key')
        'bar'
        >>> list(r)
        ['KEY']
        >>> [k for k in r]
        ['KEY']
        >>> data = {
        ...     "value": {'value': 'the title', 'type': 'text'},
        ...     "key": 'title',
        ... }
        >>> r = DotDict(data)
        >>> list(r)
        ['value', 'key']
        >>> [k for k in r]
        ['value', 'key']
        >>> DotDict({'start': 0, 'count': {'type': 'int', 'value': '5'}})
        {'start': 0, 'count': 5}
        >>> DotDict(**{'a': 1, 'b': 2})
        {'a': 1, 'b': 2}

    """

    def __init__(
        self, data: Mapping[str, VT] | DotDictInput[VT] | None = None, **kwargs: VT
    ):
        super().__init__()
        self.update(data, **kwargs)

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
    def dictize[V](cls, value: Mapping[str, V], key: Key) -> V | None: ...
    @overload
    @classmethod
    def dictize[V, D](
        cls,
        value: Mapping[str, V],
        key: Key | None = ...,
        default: D | None = ...,
        **kwargs: V,
    ) -> V | D | None: ...
    @overload
    @classmethod
    def dictize[V](cls, value: V) -> V: ...
    @classmethod
    def dictize[V](
        cls,
        value: Mapping[str, V] | object,
        key: Key | None = None,
        default: object | None = None,
        **kwargs: object,
    ) -> object:
        if is_mapping(value):
            mapping = value

            if cls.is_self(mapping):
                result: object = mapping
            else:
                result = DotDict[object](mapping)

            if key is not None or kwargs:
                result = result.get(key=key, default=default, **kwargs)
        else:
            result = value

        return result

    @overload
    def _parse_value(
        self,
        value: Mapping[str, VT],
        key: str | int,
        default: D | None = ...,
        **kwargs: VT,
    ) -> VT | dict[str, VT] | ItemOrValue | D | None: ...
    @overload
    def _parse_value(
        self,
        value: list[VT] | tuple[VT, ...],
        key: str | int,
        default: object | None = ...,
        **kwargs: VT,
    ) -> RikoList | BasicValue: ...
    @overload
    def _parse_value[V, D](
        self, value: V, key: str | int, default: D | None = ..., **kwargs: VT
    ) -> V | D | None: ...
    def _parse_value(  # noqa: C901
        self, value: object, key: str | int, default: object | None = None, **kwargs: VT
    ) -> object:
        """
        Parse value helper.

        Examples:
            >>> dd = DotDict()
            >>> dd._parse_value([10, 20], 1, 'missing')
            20
            >>> dd._parse_value([10, 20], 5, 'missing')
            'missing'
            >>> dd._parse_value([{'b': 1}, {'b': 2}], 'b', 'missing')
            [1, 2]
            >>> dd._parse_value([{'b': 1}, {'b': 2}], 'z', 'missing')
            'missing'

        """
        parsed = default
        msg = f"Ignoring unsupported key {key} to access {{0}} value {{1}}."

        if is_mapping(value):
            if isinstance(key, str):
                dd_value = value if self.is_self(value) else DotDict(value)

                if key in dd_value:
                    parsed = dd_value[key]
                else:
                    parsed = _resolve_absent_key(value, key, default, **kwargs)
            else:
                logger.warning(msg.format("Mapping", value))
        elif (
            isinstance(key, str) and is_known_sequence(value) and is_mapping_seq(value)
        ):
            try:
                parsed = [v[key] for v in value]
            except (KeyError, IndexError):
                parsed = default
        elif isinstance(key, int) and is_known_sequence(value) and is_value_seq(value):
            try:
                parsed = value[key]
            except IndexError:
                parsed = default
        elif is_known_sequence(value) and (
            is_value_seq(value) or is_mapping_seq(value)
        ):
            logger.warning(msg.format("submapping", value[0]))
        elif is_known_sequence(value):
            parsed = list(value)
        elif value is not None:
            parsed = value

        return parsed

    def __getitem__(self, key: Key) -> VT:
        """
        __getitem__.

        Examples:
            >>> r = DotDict({'key': 'bar'})
            >>> r['key']
            'bar'
            >>> r['KEY']
            'bar'

        """
        keys = parse_item_key(key)
        value = raw_get(self, keys[0])

        if len(keys) > 1:
            key = ".".join(keys[1:])
            msg = f"Ignoring unsupported key {key} to access non-mapping value {value}."

            if is_mapping(value):
                nested = value if self.is_self(value) else DotDict(value)
                value = typing.cast("VT", nested[key])  # noqa: TID251
            else:
                logger.warning(msg)

        result = value

        if is_mapping(value):
            parsed = resolve_sentinel(value, default=value)
            result = typing.cast("VT", self.dictize(parsed))  # noqa: TID251

        return result

    def __contains__(self, key: object) -> bool:
        """
        Checks whether a key, dotted path, or subkey mapping resolves to a value.

        Examples:
            >>> r = DotDict({'A': {'content': 'value'}})
            >>> 'a' in r
            True
            >>> 'a.content' in r
            True
            >>> 'b' in r
            False
            >>> 5 in r
            False

        """
        if isinstance(key, str):
            if "." in key:
                try:
                    self[key]
                except KeyError:
                    contained = False
                else:
                    contained = True
            else:
                contained = key.lower() in self._store
        elif is_mapping(key) and isinstance(subkey := key.get("subkey"), str):
            contained = subkey.lower() in self._store
        else:
            contained = False

        return contained

    def __setitem__(self, key: str, value: VT) -> None:
        """
        __setitem__.

        Examples:
            >>> r = DotDict({'author': 'bar'})
            >>> r
            {'author': 'bar'}
            >>> r['author.name'] = 'bar'
            >>> r
            {'author': {'name': 'bar'}}
            >>> r['author.url'] = 'example.com'
            >>> r
            {'author': {'name': 'bar', 'url': 'example.com'}}
            >>> c = DotDict({'count': 0})
            >>> c['count.total'] = 1
            >>> c
            {'count': {'total': 1}}

        """

        def reducer(item: Self, key: str) -> Self:
            if (existing := detach_nested(item, key) if key in item else None) is None:
                existing = typing.cast("VT", {})  # noqa: TID251
                raw_set(item, key, existing)

            return typing.cast("Self", existing)  # noqa: TID251

        keys = parse_item_key(key)

        if len(keys) == 1:
            CaseInsensitiveDict.__setitem__(self, key, value)
        else:
            rest, last = keys[:-1], keys[-1]
            raw_set(reduce(reducer, rest, self), last, value)

    @overload
    def __or__(self, other: SupportsKeysAndGetItem[str, VT]) -> Self: ...
    @overload
    def __or__[T](self, other: SupportsKeysAndGetItem[str, T]) -> DotDict[VT | T]: ...
    def __or__[T](
        self, other: SupportsKeysAndGetItem[str, T]
    ) -> Self | DotDict[VT | T]:
        """
        Merge another mapping, widening the value type to cover both mappings.

        Examples:
            >>> r = DotDict({'key': 'bar'})
            >>> r | {'key': 'baz'}
            {'key': 'baz'}
            >>> r | DotDict({'key': 'baz'})
            {'key': 'baz'}

        """
        dd: DotDict[VT | T] = DotDict(self)
        dd.update(other)
        return dd

    @overload
    def get(self, key: Key | None, default: None = None) -> VT | None: ...
    @overload
    def get(self, key: Key | None, default: D) -> D: ...
    @overload
    def get(  # pyright: ignore[reportOverlappingOverload]
        self, key: Key | None, default: D | VT
    ) -> D | VT: ...
    @overload
    def get(self) -> VT: ...
    @overload
    def get(self, **kwargs: VT) -> VT | None: ...
    def get(  # pyright: ignore[reportInconsistentOverload]
        self, key: Key | None = None, default: D | None = None, **kwargs: VT
    ) -> Self | VT | D | Item | dict[str, VT] | PrimitiveValue:
        """
        Retrieves a value from a DotDict.

        Examples:
            >>> r = DotDict({'key': 'bar'})
            >>> r.get('key')
            'bar'
            >>> r.get('KEY')
            'bar'
            >>> r.get('baz')
            >>> r = DotDict({"terminal": "attrs_1", "type": "text"})
            >>> r.get()
            {'terminal': 'attrs_1', 'type': 'text'}
            >>> r.get(attrs_1=iter(['baz']))
            'baz'
            >>> r.get(attrs_1=iter([{'content': 'baz'}]))
            {'content': 'baz'}
            >>> r.get('subkey')
            >>> attrs = {
            ...     "value": {"terminal": "attrs_1", "type": "text"},
            ...     "key": {"type": "text", "value": "title"},
            ... }
            >>> r = DotDict({'attrs': attrs})
            >>> r.get('attrs')
            {'value': {'terminal': 'attrs_1', 'type': 'text'}, 'key': 'title'}
            >>> r.get('attrs.key')
            'title'
            >>> r.get('attrs.value')
            {'terminal': 'attrs_1', 'type': 'text'}
            >>> r.get('subkey')
            >>> r.get('attrs.value', attrs_1=iter([{'content': 'baz'}]))
            {'content': 'baz'}
            >>> r.get('attrs.value.content', attrs_1=iter([{'content': 'baz'}]))
            'baz'
            >>> r.get('attrs.value.foo', attrs_1=iter([{'content': 'baz'}]))
            >>> r = DotDict({'stanzas': {'verses': ['verse1', 'verse2']}})
            >>> r.get('stanzas.verses')
            ['verse1', 'verse2']
            >>> r.get('stanzas.verses.1')
            'verse2'

        """
        keys = parse_item_key(key)
        item = self

        if keys:
            for k in keys:
                try:
                    k = int(k)
                except ValueError:
                    pass

                item = self._parse_value(item, k, default=default, **kwargs)
        else:
            item = resolve_sentinel(item, default=item, **kwargs)

        if is_mapping(item) and is_sentinel(item, **kwargs):
            item = resolve_sentinel(item, default=default, **kwargs)

        return self.dictize(item)

    def copy(self) -> Self:
        return type(self)(self)

    def delete(self, key: str) -> None:
        """
        Deletes a root or nested key.

        Matching is case-insensitive at every level, including nested plain-dict values.

        Examples:
            >>> r = DotDict({'author': {'name': 'bar', 'url': 'x.com'}})
            >>> r.delete('AUTHOR.NAME')
            >>> r.asdict()
            {'author': {'url': 'x.com'}}

        """

        def reducer(item: Self | None, key: str) -> Self | None:
            if item and key and (matched := match_key(item, key)):
                value = detach_nested(item, matched)
            else:
                value = None

            return typing.cast("Self | None", value)  # noqa: TID251

        keys = parse_item_key(key)
        rest, last = keys[:-1], keys[-1]

        if len(keys) == 1 and match_key(self, key):
            CaseInsensitiveDict.__delitem__(self, key)  # noqa: PLC2801
        elif (reduced := reduce(reducer, rest, self)) is not None and (
            matched := match_key(reduced, last)
        ) is not None:
            del reduced[matched]

    @overload
    def update(self, data: SupportsKeysAndGetItem[str, VT]) -> None: ...
    @overload
    def update(self, data: SupportsKeysAndGetItem[str, VT], **kwargs: VT) -> None: ...
    @overload
    def update(self, data: DotDictInput[VT]) -> None: ...
    @overload
    def update(self, data: DotDictInput[VT], **kwargs: VT) -> None: ...
    @overload
    def update(self, **kwargs: VT) -> None: ...
    @overload
    def update(self, data: None) -> None: ...
    def update(  # pyright: ignore[reportInconsistentOverload]
        self,
        data: SupportsKeysAndGetItem[str, VT] | DotDictInput[VT] | None = None,
        **kwargs: VT,
    ):
        """
        Updates the DotDict with new data.

        Supports dot notation for nested keys.

        Examples:
            >>> r = DotDict({'author': 'bar'})
            >>> r
            {'author': 'bar'}
            >>> r.update({'author.name': 'bar', 'author.url': 'example.com'})
            >>> r
            {'author': {'name': 'bar', 'url': 'example.com'}}
            >>> r = DotDict({'author.name': 'bar', 'author.url': 'example.com'})
            >>> r
            {'author': {'name': 'bar', 'url': 'example.com'}}

        """
        if is_mapping(data):
            data = typing.cast("Mapping[str, VT]", data)  # noqa: TID251

            if self.is_self(data) and kwargs:
                _dict = data | kwargs
            elif self.is_self(data):
                self._store.update(data._store)
                _dict = {}
            elif kwargs or any("." in k for k in data):
                _dict = {**data, **kwargs}
            else:
                for key, value in data.items():
                    CaseInsensitiveDict.__setitem__(self, key, value)  # noqa: PLC2801

                _dict = {}
        elif data:
            _dict = dict(data, **kwargs)
        else:
            _dict = kwargs

        if dot_keys := [k for k in _dict if "." in k]:
            # skip key if a subkey redefines it
            # i.e., 'author.name' has precedence over 'author'
            skip_keys = {".".join(parse_key(key)[:-1]) for key in dot_keys}
            items = [(k, _dict[k]) for k in _dict if k not in skip_keys]
        else:
            items = _dict.items()

        for key, value in items:
            self[key] = value

    def asdict(self, key: Key | None = None, **kwargs: VT) -> dict[str, VT | None]:
        """
        Formats a DotDict as a standard dictionary.

        Examples:
            >>> plain = DotDict({'a': {'value': 'bar'}})
            >>> plain
            {'a': {'value': 'bar'}}
            >>> plain.asdict()
            {'a': {'value': 'bar'}}
            >>> typed = DotDict({'a': {'value': 'baz', 'type': 'text'}})
            >>> typed
            {'a': 'baz'}
            >>> typed.asdict()
            {'a': 'baz'}

        """
        items = gen_dict(self, key=key, default_key="self", **kwargs)
        return dict(items)
