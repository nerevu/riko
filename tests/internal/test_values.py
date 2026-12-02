# vim: sw=4:ts=4:expandtab
"""Provides internal tests for canonical encoding, casts, dates, parsing, and graphs."""

from __future__ import annotations

import time
import typing
from contextlib import contextmanager
from dataclasses import dataclass, make_dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, localcontext
from enum import Enum, StrEnum
from graphlib import CycleError
from hashlib import blake2b
from io import BytesIO, StringIO
from json import dumps, loads
from logging import ERROR, WARNING
from math import inf
from operator import add, itemgetter, methodcaller
from pathlib import PurePosixPath, PureWindowsPath
from time import struct_time
from types import SimpleNamespace
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    NotRequired,
    Required,
    TypedDict,
    assert_type,
    cast,
)
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from attrs import define
from dateutil.relativedelta import relativedelta
from feedparser import FeedParserDict
from urllib3.response import HTTPResponse

from riko.base import _exceptions as errors
from riko.base import _guards as guards
from riko.base._config import STREAMING_THRESHOLD, load_settings
from riko.base._dateutils import TZINFOS
from riko.base._exceptions import (
    CyclicIdentityError,
    IdentityEncodingError,
    InvalidPipelineError,
)
from riko.base._graph import (
    cyclic_nodes,
    descendants,
    native_topological_sort,
    topological_sort,
)
from riko.base._guards import (
    AsyncClosable,
    SyncClosable,
    _check_strict_protocol,
    get_async_closer,
    get_sync_closer,
    isinstance_strict,
    require_listlike,
    require_mapping,
)
from riko.base._iterutils import gen_non_null
from riko.base._logging import get_logger, set_log_level
from riko.base._paths import get_path
from riko.base._recordutils import field_names
from riko.base._require_guards import (
    normalize_strs,
    require_finite,
    require_from_attrs,
    require_from_form,
    require_from_keys,
    require_from_typed_dict,
    require_str,
    require_strlike,
    typed_dict_keys,
)
from riko.base._sentinels import MISSING
from riko.base._typing import require_enum
from riko.coercion import _canonical
from riko.coercion import cast as cast_module
from riko.coercion._canonical import (
    IdentityAccumulator,
    IdentityDomain,
    canonical_bytes,
    canonical_json,
    canonicalize,
    digest,
    repr_cache,
)
from riko.coercion._dataclass import fromdict
from riko.coercion._dates import (
    _parse_date_cached,
    datetime_to_datedict,
    get_relative_date,
    parse_date_string,
    resolve_aware_datetime,
)
from riko.coercion._sequences import listize
from riko.coercion.cast import cast_datetime, cast_value, resolve_cast_type
from riko.definitions._nodes import ModuleNode, StreamEdge, WriteNode, require_binding
from riko.definitions._write import WriteMode
from riko.io._sync import Fetch
from riko.modules._sortutils import def_itemgetter
from riko.parsing import documents
from riko.parsing._dotdict import DotDict, match_key
from riko.parsing.config import conf_is_dynamic, get_skip, resolve_conf
from riko.parsing.documents import XML_PARSER, any2dict
from riko.rss.feeds import augment_entries, resolve_date
from riko.types import _workflow as workflow_types
from riko.types._enums import CastType, Executor
from riko.types._feed import (
    EMPTY_METADATA,
    FeedResult,
    FeedState,
    Metadata,
    _ItemEnvelope,
)
from riko.types._frozendict import FrozenDict, freeze
from riko.types._pipedef import Embed, PipeModule
from riko.types._rss import ParserRSSEntry
from riko.types._workflow import Endpoint, WorkflowEdge, WorkflowIndex
from riko.types._workflow import PortEdge as EdgeBase
from tests import ROUND_TRIPS
from tests._execution import build_workflow
from tests._loopback import ForwardOnly

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from riko.types._frozendict import FrozenSetMapping
    from riko.types._scalars import BasicValue
    from riko.types._wrappers import Func

type _UnavailableAlias = BasicValue | int
type _Coord = _Point | int | str

_INVALID: list[tuple[Func[object], object]] = [
    (require_str, 1),
    (require_strlike, 1),
    (require_finite, float("nan")),
    (require_mapping, "abc"),
    (require_listlike, "abc"),
]

_UNSORTABLE = object()
NOON_UTC = datetime(2020, 6, 15, 12, tzinfo=UTC)
NOON_TT = time.struct_time((2020, 6, 15, 12, 0, 0, 0, 0, -1))
NOON_EST = datetime(2020, 6, 15, 7, tzinfo=timezone(timedelta(hours=-5)))

GOLDEN_BYTES = {
    "none": (None, b'["none",null]'),
    "float": (1.0, b'["float","1.0"]'),
    "decimal": (Decimal("1.00"), b'["dec","1"]'),
    "bytes": (b"\x00\xff", b'["bytes","00ff"]'),
    "list": ([1, 2], b'["list",[["int","1"],["int","2"]]]'),
    "tuple": ((1, 2), b'["tup",[["int","1"],["int","2"]]]'),
    "set": ({3, 1, 2}, b'["set",[["int","1"],["int","2"],["int","3"]]]'),
    "map": (
        {"b": 1, "a": 2},
        b'["map",[[["str","a"],["int","2"]],[["str","b"],["int","1"]]]]',
    ),
    "uuid": (
        UUID("12345678-1234-5678-1234-567812345678"),
        b'["uuid","12345678123456781234567812345678"]',
    ),
    "path": (PurePosixPath("a/b"), b'["path","posix","a/b"]'),
    "date": (date(2020, 6, 15), b'["date","2020-06-15"]'),
    "datetime": (NOON_UTC, b'["dt","2020-06-15T12:00:00+00:00"]'),
    "inf": (float("inf"), b'["float","inf"]'),
    "neg-inf": (float("-inf"), b'["float","-inf"]'),
    "nan": (float("nan"), b'["float","nan"]'),
}

REPEATABLE_VALUE = {"a": [1, 2], "b": (3, 4), "c": {5, 6}}

GOLDEN_DIGESTS = {
    "int": (1, IdentityDomain.FINGERPRINT, "ebb3c2ff18d2f89da7fdcf8e6f3a8afa"),
    "str": ("a", IdentityDomain.FINGERPRINT, "17755474b85323bc8d6356df37979b11"),
}

SKIP_ITEM = {"content": "Some content"}
LARGE_JSON_RECORDS = [{"id": index, "text": "x" * 100} for index in range(12000)]
CASE_DUPLICATE_JSON = '{"X": [{"a": 1}], "x": [{"a": 2}]}'


class Color(Enum):
    RED = 1
    GREEN = 2


class Flavor(StrEnum):
    SWEET = "sweet"


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@define(frozen=True)
class Pin:
    x: int
    y: int


SIMPLE_SHAPES = [
    pytest.param("", id="empty-str"),
    pytest.param('quote " back \\ tab \t nul \x00', id="escaped-str"),
    pytest.param("caf\u00e9 \u2603 \U0001f600", id="unicode-str"),
    pytest.param(0, id="zero"),
    pytest.param(-17, id="negative-int"),
    pytest.param(10**40, id="big-int"),
    pytest.param(True, id="bool"),
    pytest.param(None, id="none"),
    pytest.param((), id="empty-tuple"),
    pytest.param(("fetch-1", ("src", 0), 5), id="nested-tuple"),
    pytest.param((1, True, None), id="tuple-with-bool"),
    pytest.param((("a", ((-1,),)), 2.5), id="tuple-with-float"),
    pytest.param(Color.RED, id="enum"),
]

DISTINCT_PAIRS = [
    pytest.param(1, 1.0, id="int-vs-float"),
    pytest.param(1.0, Decimal(1), id="float-vs-decimal"),
    pytest.param([1], (1,), id="list-vs-tuple"),
    pytest.param((1,), (True,), id="tuple-int-vs-tuple-bool"),
    pytest.param({1}, frozenset({1}), id="set-vs-frozenset"),
    pytest.param(NOON_UTC, date(2020, 6, 15), id="datetime-vs-date"),
    pytest.param(NOON_TT, NOON_UTC, id="struct-time-vs-datetime"),
    pytest.param(PureWindowsPath("a/b"), PurePosixPath("a/b"), id="windows-vs-posix"),
    pytest.param(Color.RED, 1, id="enum-vs-int"),
    pytest.param(Flavor.SWEET, "sweet", id="strenum-vs-str"),
    pytest.param(Pin(1, 2), Point(1, 2), id="attrs-vs-dataclass"),
]

EQUIVALENT_PAIRS = [
    pytest.param(
        {1: "x", "a": "y", (2, 3): "z"},
        {(2, 3): "z", "a": "y", 1: "x"},
        id="mixed-key-order",
    ),
    pytest.param({1, 2, 3}, {3, 2, 1}, id="set-order"),
    pytest.param(-0.0, 0.0, id="negative-zero"),
    pytest.param(Decimal("1.0"), Decimal("1.000"), id="decimal-exponent"),
    pytest.param(Decimal("-0"), Decimal(0), id="decimal-negative-zero"),
    pytest.param(Decimal("-0.00"), Decimal(0), id="decimal-negative-zero-exponent"),
    pytest.param(datetime(2020, 6, 15, 12), NOON_UTC, id="naive-datetime-utc"),
    pytest.param(NOON_EST, NOON_UTC, id="aware-datetime-utc"),
    pytest.param(
        {(1, (2, 3)): "x", (1, 2, 3): "y"},
        {(1, 2, 3): "y", (1, (2, 3)): "x"},
        id="nested-tuple-keys",
    ),
    pytest.param(REPEATABLE_VALUE, REPEATABLE_VALUE, id="repeatable"),
]


class TestCanonicalBytes:
    @pytest.mark.parametrize(
        ("value", "expected"), GOLDEN_BYTES.values(), ids=GOLDEN_BYTES.keys()
    )
    def test_golden_canonical_bytes(self, value, expected):
        assert canonical_bytes(value) == expected

    @pytest.mark.parametrize(("left", "right"), DISTINCT_PAIRS)
    def test_conflatable_types_stay_distinct(self, left, right):
        assert canonical_bytes(left) != canonical_bytes(right)

    @pytest.mark.parametrize(("left", "right"), EQUIVALENT_PAIRS)
    def test_equivalent_values_encode_identically(self, left, right):
        assert canonical_bytes(left) == canonical_bytes(right)

    def test_distinct_nan_keys_sort_by_full_pair(self):
        first, second = float("nan"), float("nan")
        forward = {first: "x", second: "y"}
        reverse = {second: "y", first: "x"}
        assert len(forward) == len(reverse) == 2
        assert canonical_bytes(forward) == canonical_bytes(reverse)

    def test_decimal_encoding_ignores_ambient_context_precision(self):
        value = Decimal("123456.789")

        with localcontext() as ctx:
            ctx.prec = 1
            low = canonical_bytes(value)

        with localcontext() as ctx:
            ctx.prec = 60
            high = canonical_bytes(value)

        assert low == high == canonical_bytes(value)

    @pytest.mark.parametrize(
        "record", [pytest.param(Point, id="dataclass"), pytest.param(Pin, id="attrs")]
    )
    def test_record_encodes_by_type_and_fields(self, record):
        assert canonical_bytes(record(1, 2)) == canonical_bytes(record(1, 2))
        assert canonical_bytes(record(1, 2)) != canonical_bytes(record(2, 1))

    @pytest.mark.parametrize("value", SIMPLE_SHAPES)
    def test_simple_shapes_encode_as_the_general_path_does(self, value):
        assert canonical_bytes(value) == canonical_json(canonicalize(value))

    def test_cyclic_structure_is_rejected(self):
        data: list[object] = [1]
        data.append(data)

        with pytest.raises(CyclicIdentityError):
            canonicalize(data)

    def test_unsupported_value_raises(self):
        with pytest.raises(IdentityEncodingError):
            canonicalize(object())

    def test_lone_surrogate_string_raises_encoding_error(self):
        with pytest.raises(IdentityEncodingError):
            canonical_bytes("\ud800")


class TestDigest:
    @pytest.mark.parametrize(
        ("value", "domain", "expected"),
        GOLDEN_DIGESTS.values(),
        ids=GOLDEN_DIGESTS.keys(),
    )
    def test_golden_digests(self, value, domain, expected):
        result = digest(value, domain)
        assert result == expected
        assert len(result) == 32

    def test_digest_is_stable_across_processes_with_different_hash_seeds(
        self, hash_seed_probes
    ):
        assert len({probes["digest"] for probes in hash_seed_probes.values()}) == 1


class TestIdentityAccumulator:
    def test_incremental_fold_matches_reference_fold(self):
        domain = IdentityDomain.GENERATION
        accumulator = IdentityAccumulator(domain)
        accumulator.add("a")
        accumulator.add(1)
        header = f"riko-identity:{_canonical.IDENTITY_FORMAT_VERSION}:{domain.value}"
        folded = b"\x00" + canonical_bytes("a") + b"\x00" + canonical_bytes(1)
        expected = blake2b(header.encode() + folded, digest_size=16).hexdigest()
        assert accumulator.digest() == expected

    def test_domains_stay_separate(self):
        generation = IdentityAccumulator(IdentityDomain.GENERATION)
        fingerprint = IdentityAccumulator(IdentityDomain.FINGERPRINT)
        generation.add(1)
        fingerprint.add(1)
        assert generation.digest() != fingerprint.digest()

    def test_reading_the_digest_leaves_the_fold_open(self):
        accumulator = IdentityAccumulator(IdentityDomain.GENERATION)
        accumulator.add(1)
        first = accumulator.digest()
        assert accumulator.digest() == first
        accumulator.add(2)
        assert accumulator.digest() != first

    def test_fold_is_order_sensitive(self):
        forward = IdentityAccumulator(IdentityDomain.GENERATION)
        reverse = IdentityAccumulator(IdentityDomain.GENERATION)

        for value in (1, 2):
            forward.add(value)

        for value in (2, 1):
            reverse.add(value)

        assert forward.digest() != reverse.digest()


class TestMetadata:
    def test_reserved_names_resolve_to_the_mapping_interface(self):
        metadata = Metadata({"items": 1, "get": 2})
        assert metadata["items"] == 1
        assert metadata["get"] == 2
        assert callable(metadata.items)
        assert metadata.get("items") == 1

    def test_metadata_canonicalizes_by_contents(self):
        data = {"title": "News", "count": 2}
        assert canonical_bytes(Metadata(data)) == canonical_bytes(data)
        assert digest(Metadata(data), IdentityDomain.GENERATION) == digest(
            data, IdentityDomain.GENERATION
        )

    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_metadata_round_trips(self, round_trip):
        copied = round_trip(Metadata({"title": "News"}))
        assert isinstance(copied, Metadata)
        assert copied.title == "News"
        assert repr(copied) == "Metadata({'title': 'News'})"

    def test_missing_attribute_raises_attribute_error(self):
        with pytest.raises(AttributeError):
            _ = EMPTY_METADATA.title


class TestItemEnvelope:
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_envelope_round_trips(self, round_trip):
        generation = ("split", ("fetch", 0), 1)
        envelope = _ItemEnvelope({"x": 1}, "k", generation, Metadata({"a": 1}))
        assert round_trip(envelope) == envelope

    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_missing_identity_survives_a_round_trip(self, round_trip):
        copied = round_trip(_ItemEnvelope({"x": 1}))
        assert copied.item_key is MISSING
        assert copied.generation is MISSING


class TestFeedResult:
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_feed_result_round_trips(self, round_trip):
        state = FeedState("cursor", Metadata({"etag": "abc"}))
        result = FeedResult((1, 2), Metadata({"title": "News"}), state)
        assert round_trip(result) == result


class _Opaque:
    pass


def _counting_cache() -> tuple[list[object], repr_cache[int]]:
    calls: list[object] = []

    @repr_cache
    def tally(value: object) -> int:
        calls.append(value)
        return len(calls)

    return calls, tally


NATIVE_KEY_PAIRS = [
    pytest.param(1, True, id="int-bool"),
    pytest.param(1, 1.0, id="int-float"),
    pytest.param("x", b"x", id="str-bytes"),
    pytest.param(Flavor.SWEET, "sweet", id="strenum-str"),
    pytest.param(0, None, id="int-none"),
]


class TestReprCache:
    def test_scalar_arguments_skip_canonical_encoding(self, monkeypatch):
        encoded: list[object] = []
        spy = lambda value: encoded.append(value) or canonical_bytes(value)
        monkeypatch.setattr(_canonical, "canonical_bytes", spy)
        calls, tally = _counting_cache()
        assert (tally(42), tally(42), tally("42")) == (1, 1, 2)
        assert encoded == []
        assert (tally({"a": 1}), tally({"a": 1})) == (3, 3)
        assert len(encoded) == 2
        assert len(calls) == 3

    def test_fresh_nans_share_one_entry(self):
        _, tally = _counting_cache()
        assert (tally(float("nan")), tally(float("nan"))) == (1, 1)
        assert tally.cache_info().currsize == 1

    @pytest.mark.parametrize(("left", "right"), NATIVE_KEY_PAIRS)
    def test_native_keys_keep_distinct_types_apart(self, left, right):
        _, tally = _counting_cache()
        assert (tally(left), tally(right)) == (1, 2)
        assert (tally(left), tally(right)) == (1, 2)

    def test_repr_cache_memoizes_lone_surrogate_strings(self):
        _, tally = _counting_cache()
        assert (tally("\ud800"), tally("\ud800")) == (1, 1)

    def test_nested_unsupported_bypasses_cache_and_reaches_fn(self):
        """
        Bypass caching when a container holds an unsupported object.

        Distinct instances must neither collide nor be replaced by the sentinel.
        """
        calls, record = _counting_cache()
        first, second = _Opaque(), _Opaque()
        record({"x": first})
        record({"x": second})

        assert len(calls) == 2
        assert cast("dict", calls[0])["x"] is first
        assert cast("dict", calls[1])["x"] is second


_TERMINAL_REF = {"terminal": "rep", "type": "text"}
_IMG_ITEM = {"img": {"src": "a.png"}}
_IMG_SUBKEY = {"subkey": "img.src", "type": "text"}

# Each row: item, conf, terminal stream contents by name, expected output.
RESOLVED_CONFS = [
    pytest.param(
        None,
        {"part": _TERMINAL_REF},
        {"rep": ["x", "y"]},
        {"part": "x"},
        id="terminal-ref-supplied",
    ),
    pytest.param(
        None, _TERMINAL_REF, {"rep": ["x", "y"]}, "x", id="top-level-terminal-ref"
    ),
    pytest.param(
        None,
        {"part": _TERMINAL_REF},
        {"rep": []},
        {"part": None},
        id="terminal-ref-exhausted",
    ),
    pytest.param(
        None,
        {"part": {"Terminal": "rep", "TYPE": "text"}},
        {"other": ["x"]},
        {"part": {"terminal": "rep", "type": "text"}},
        id="terminal-ref-unsupplied",
    ),
    pytest.param(
        None,
        {"rule": [{"find": "a", "replace": _TERMINAL_REF}]},
        {"rep": ["x"]},
        {"rule": [{"find": "a", "replace": "x"}]},
        id="terminal-ref-in-rule-list",
    ),
    pytest.param(
        DotDict(_IMG_ITEM),
        {"src": _IMG_SUBKEY},
        {},
        {"src": "a.png"},
        id="dotted-subkey-dotdict-item",
    ),
    pytest.param(
        _IMG_ITEM,
        {"src": _IMG_SUBKEY},
        {},
        {"src": "a.png"},
        id="dotted-subkey-dict-item",
    ),
    pytest.param(
        None,
        {"A": {"B": {"C": 1}}},
        {},
        {"a": {"b": {"c": 1}}},
        id="keys-lowercased-when-nested",
    ),
    pytest.param(
        None,
        make_dataclass("Conf", [("Field", str)])("x"),
        {},
        {"field": "x"},
        id="dataclass-conf",
    ),
    pytest.param(
        None, {"type": "module", "value": 5}, {}, 5, id="module-value-passes-through"
    ),
    pytest.param(
        {"summary": {"type": "text/html", "value": "<b>"}},
        {"s": {"subkey": "summary", "type": "text"}},
        {},
        {"s": {"type": "text/html", "value": "<b>"}},
        id="subkey-typed-shaped-item",
    ),
]

EMPTY_SUBKEY_CONFS = [
    pytest.param({"type": "text", "subkey": "", "value": "x"}, id="empty-subkey"),
    pytest.param({"s": {"type": "text", "subkey": ""}}, id="nested-empty-subkey"),
]


class TestResolveConf:
    @pytest.mark.parametrize(("item", "conf", "streams", "expected"), RESOLVED_CONFS)
    def test_resolves_conf(self, item, conf, streams, expected):
        terminals = {name: iter(values) for name, values in streams.items()}
        assert resolve_conf(item, conf=conf, **terminals) == expected

    @pytest.mark.parametrize("conf", EMPTY_SUBKEY_CONFS)
    def test_an_empty_subkey_is_static(self, conf):
        assert not conf_is_dynamic(conf)
        assert resolve_conf({"": "y"}, conf=conf) == resolve_conf(None, conf=conf)

    def test_each_call_parses_afresh(self):
        conf = {"field": {"type": "text", "value": "x"}}
        first, second = resolve_conf(None, conf=conf), resolve_conf(None, conf=conf)
        assert first == second
        assert first is not second

    def test_a_location_value_is_left_uncast(self):
        conf = {"type": "location", "value": "isle of wight, uk"}
        assert resolve_conf(None, conf=conf) == "isle of wight, uk"

    def test_typed_value_holding_a_mapping_raises(self):
        conf = {"type": "text", "value": {"a": 1}}

        with pytest.raises(InvalidPipelineError, match="unresolved input reference"):
            resolve_conf(None, conf=conf)

    def test_terminal_ref_to_a_non_stream_raises(self):
        with pytest.raises(InvalidPipelineError, match="terminal 'rep'"):
            resolve_conf(None, conf={"part": _TERMINAL_REF}, rep="text")


@pytest.fixture
def tokyo():
    with _local_zone("Asia/Tokyo"):
        yield


ABSOLUTE_DATES = [
    pytest.param("Jan. 12, 2001", (2001, 1, 12), id="dotted-month"),
    pytest.param("10/21/1958", (1958, 10, 21), id="slashed"),
    pytest.param("15 JUN 06", (2006, 6, 15), id="day-month-year"),
]
OUT_OF_RANGE_DATES = [
    pytest.param(10**19, id="epoch-overflow"),
    pytest.param(99999999999999999, id="epoch-past-time-t"),
    pytest.param("99999999999999999999", id="digit-string"),
]


class TestCastDatetime:
    @pytest.mark.parametrize(("value", "expected"), ABSOLUTE_DATES)
    def test_absolute_date_strings(self, value, expected):
        result = cast_datetime(value)
        assert result is not None
        assert (result.year, result.month, result.day) == expected

    def test_plain_date_string_never_consults_the_clock(self, monkeypatch):
        zones: list[bool] = []
        load_local_tz = cast_module.load_local_tz
        spy = lambda **kwargs: zones.append(True) or load_local_tz(**kwargs)
        monkeypatch.setattr(cast_module, "load_local_tz", spy)
        assert cast_datetime("Jan. 12, 2001") is not None
        assert zones == []
        assert cast_datetime("today") is not None
        assert zones == [True]

    def test_relative_date_strings_offset_from_today(self):
        today = cast_datetime("today")
        assert today is not None
        assert cast_datetime("+3 days") == today + timedelta(days=3)
        assert cast_datetime("-10 weeks") == today - timedelta(weeks=10)
        assert cast_datetime("last year") == today - relativedelta(years=1)

    def test_epoch_seconds(self):
        result = cast_datetime(1181230100)
        assert result is not None
        assert int(result.timestamp()) == 1181230100

    @pytest.mark.usefixtures("tokyo")
    def test_defaults_to_utc(self):
        if dt := cast_datetime("now"):
            offset = dt.utcoffset()
        else:
            offset = None

        assert offset == timedelta(0)

    @pytest.mark.usefixtures("tokyo")
    def test_honors_local_tz(self):
        if dt := cast_datetime("now", try_local_tz=True):
            offset = dt.utcoffset()
        else:
            offset = None

        assert offset == timedelta(hours=9)

    @pytest.mark.parametrize("value", OUT_OF_RANGE_DATES)
    def test_out_of_range_date_raises_value_error(self, value):
        with pytest.raises(ValueError, match="out of range"):
            cast_datetime(value)

    def test_other_os_errors_propagate(self, monkeypatch):
        def gmtime(_):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(cast_module, "gmtime", gmtime)

        with pytest.raises(PermissionError, match="denied"):
            cast_datetime(1)

    def test_rejects_non_date_values(self):
        with pytest.raises(TypeError, match="not date-like"):
            cast_datetime({"year": 2020})  # pyright: ignore[reportArgumentType]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="a settable date timezone is not yet implemented: with try_local_tz, "
        "named days ('now') use the local zone but counted offsets ('+1 seconds') "
        "stay UTC",
    )
    @pytest.mark.usefixtures("tokyo")
    def test_relative_offsets_share_the_named_day_zone(self):
        named = cast_datetime("now", try_local_tz=True)
        offset = cast_datetime("+1 seconds", try_local_tz=True)
        assert named is not None
        assert offset is not None
        assert offset.utcoffset() == named.utcoffset()

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="exact-time arithmetic for sub-day offsets in a named zone is not yet "
        "implemented: hours are added to the wall clock, so an offset across a "
        "daylight-saving change is an hour short",
    )
    def test_sub_day_offsets_count_exact_time_across_dst(self):
        paris = ZoneInfo("Europe/Paris")
        before_change = datetime(2023, 3, 25, 22, tzinfo=paris)
        result = get_relative_date("hours", 8, add, before_change)
        assert result == datetime(2023, 3, 26, 7, tzinfo=paris)


# Each row: content whose cast overflows, and the cast type's default.
CAST_DEFAULTS = [
    pytest.param("foo", CastType.FLOAT, float("nan"), id="float-unparseable"),
    pytest.param("foo", CastType.DECIMAL, Decimal("NaN"), id="decimal-unparseable"),
    pytest.param("foo", CastType.INT, 0, id="int-unparseable"),
    pytest.param("inf", CastType.INT, 0, id="int-inf"),
]


class TestCastValue:
    @pytest.mark.parametrize(("content", "typ", "expected"), CAST_DEFAULTS)
    def test_unparseable_or_overflowing_content_degrades_to_the_default(
        self, content, typ, expected
    ):
        assert repr(cast_value(content, typ)) == repr(expected)

    def test_a_datetime_casts_to_its_date(self):
        moment = datetime(2010, 10, 14, 5, tzinfo=UTC)
        assert cast_value(moment, CastType.DATE) == date(2010, 10, 14)


class TestOverloadTypes:
    def test_unparseable_date_casts_are_none(self):
        moment = cast_value("abc", CastType.DATETIME)
        day = cast_value("abc", CastType.DATE)

        assert_type(moment, datetime | None)
        assert_type(day, date | None)
        assert (moment, day) == (None, None)

    def test_freeze_types_nested_containers_as_frozen(self):
        listed = freeze({"a": [1, 2]})
        nested = freeze({"a": {"c": 1}})
        records = freeze([{"a": 1}])

        assert_type(listed, FrozenDict[str, tuple[int, ...]])
        assert_type(nested, FrozenDict[str, FrozenDict[str, int]])
        assert_type(records, tuple[FrozenDict[str, int], ...])
        assert listed["a"] == (1, 2)
        assert isinstance(nested["a"], FrozenDict)
        assert isinstance(records[0], FrozenDict)

    def test_listize_wraps_strings_and_bytes(self):
        text = listize("ab")
        data = listize(b"ab")

        assert_type(text, list[str])
        assert_type(data, list[bytes])
        assert (text, data) == (["ab"], [b"ab"])

    def test_key_guards_return_object_values(self):
        point = require_from_keys({"x"}, {"y"}, "point")({"x": 1})
        endpoint = require_from_attrs(Endpoint)({"node_id": "a", "port": "out"})

        assert_type(point, dict[str, object])
        assert_type(endpoint, dict[str, object])
        assert (point, endpoint) == ({"x": 1}, {"node_id": "a", "port": "out"})


class TestResolveCastType:
    def test_unknown_name_warns_once_and_passes(self, riko_warnings):
        cast_type = resolve_cast_type("unknown")

        assert cast_type == CastType.PASS
        assert [r.levelno for r in riko_warnings.records] == [WARNING]


SORT_KEY_WARNINGS = [
    pytest.param("pass", 0, id="pass"),
    pytest.param("", 0, id="empty"),
    pytest.param("bogus", 1, id="unknown"),
]

INVALID_CAST_KEYS = [
    pytest.param("abc", "abc", id="str"),
    pytest.param(7, 7, id="int"),
    pytest.param(time.gmtime(0), time.gmtime(0), id="struct_time"),
    pytest.param({"a": 1}, "x", id="mapping"),
    pytest.param([1], "x", id="sequence"),
    pytest.param(1.5, 1.5, id="float"),
    pytest.param(_UNSORTABLE, "x", id="unsortable"),
]


class TestDefItemgetter:
    @pytest.mark.parametrize(("typ", "warnings"), SORT_KEY_WARNINGS)
    def test_uncast_types_warn_at_most_once(self, typ, warnings, riko_warnings):
        keyfunc = def_itemgetter("n", typ=typ)
        keys = [keyfunc({"n": n}) for n in (3, 1, 2)]

        assert keys == [3, 1, 2]
        assert len(riko_warnings.records) == warnings

    @pytest.mark.parametrize(("value", "expected"), INVALID_CAST_KEYS)
    def test_invalid_cast_type_keeps_scalars_and_defaults_containers(
        self, value, expected
    ):
        keyfunc = def_itemgetter("n", default="x", typ="location")
        assert keyfunc({"n": value}) == expected

    def test_an_unsortable_value_warns_and_sorts_by_the_default(self, riko_warnings):
        key = def_itemgetter("n", default="x")({"n": _UNSORTABLE})

        assert key == "x"
        assert "non-sortable object" in riko_warnings.text


@dataclass
class _Inner:
    n: int = 0


@dataclass
class _Other:
    m: int = 0


@dataclass
class _Either:
    val: _Inner | _Other | None = None


@dataclass
class _Sorted:
    dir: Literal["asc", "desc"] = "asc"


class TestFromdict:
    def test_an_ambiguous_union_field_stays_a_mapping(self):
        assert vars(fromdict(_Either, val={"m": 9}))["val"] == {"m": 9}

    def test_a_literal_field_rejects_a_value_outside_its_choices(self):
        with pytest.raises(ValueError, match="Invalid dir: 'up'"):
            fromdict(_Sorted, dir="up")


class TestParseDateString:
    def test_parsed_date_cache_is_bounded(self):
        _parse_date_cached.cache_clear()
        maxsize = _parse_date_cached.cache_info().maxsize
        assert maxsize is not None

        for second in range(maxsize + 1):
            parse_date_string(f"2015-02-01T00:00:00.{second:06d}+00:00")

        assert _parse_date_cached.cache_info().currsize == maxsize

    def test_ambiguous_cst_resolves_to_us_central(self):
        """
        Resolve ``CST`` to US Central time.

        The abbreviation is also used by China and Cuba, but the map is
        intentionally US-centric at UTC-6 rather than whichever zone sorts last.
        """
        parsed = parse_date_string("1 Feb 2015 12:00:00 CST")
        assert parsed.utcoffset() == timedelta(hours=-6)

    def test_tzinfos_capture_both_standard_and_daylight_names(self):
        """
        Preserve both standard and daylight timezone abbreviations.

        The map is built at import time, so sampling only ``now()`` can miss the
        out-of-season name. Both names must stably map to US Eastern regardless
        of import date.
        """
        assert str(TZINFOS["EST"]) == "America/New_York"
        assert str(TZINFOS["EDT"]) == "America/New_York"

    def test_non_us_abbreviation_resolves(self):
        """Abbreviations outside ``_PREFERRED_ZONES`` (e.g. ``JST``) must be present."""
        assert TZINFOS["JST"] == ZoneInfo("Asia/Tokyo")

        parsed = parse_date_string("1 Feb 2015 12:00:00 JST")
        assert parsed.utcoffset() == timedelta(hours=9)

    def test_ambiguous_abbreviations_are_stable_across_hash_seeds(
        self, hash_seed_probes
    ):
        zones = {tuple(probes["zones"]) for probes in hash_seed_probes.values()}
        assert len(zones) == 1


class NamelessZone(tzinfo):
    def tzname(self, dt: datetime | None) -> None:
        return None

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)


@contextmanager
def _local_zone(name: str) -> Generator[None]:
    if not hasattr(time, "tzset"):
        pytest.skip("tzset is POSIX-only")

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("TZ", name)
            time.tzset()
            yield
    finally:
        time.tzset()


class TestResolveAwareDatetime:
    def test_keeps_a_nameless_zone(self):
        zone = NamelessZone()
        result = resolve_aware_datetime(
            datetime(2020, 1, 1, tzinfo=zone), try_local_tz=False
        )
        assert isinstance(result, datetime)
        assert result.tzinfo is zone

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="resolving the local zone at the date's own daylight-saving offset is "
        "not yet implemented",
    )
    def test_local_zone_uses_the_dates_own_offset(self):
        zone = ZoneInfo("America/New_York")
        in_dst = bool(datetime.now(zone).dst())
        naive = datetime(2020, 1, 15, 12) if in_dst else datetime(2020, 7, 15, 12)

        with _local_zone("America/New_York"):
            result = resolve_aware_datetime(naive, try_local_tz=True)

        assert isinstance(result, datetime)
        assert result.utcoffset() == naive.replace(tzinfo=zone).utcoffset()


# Each row: an aware datetime and the zone label its date dict carries.
DATEDICT_MOMENTS = [
    pytest.param(
        datetime(2014, 12, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai")),
        "Asia/Shanghai",
        id="ambiguous-abbreviation",
    ),
    pytest.param(
        datetime(2014, 11, 2, 1, 30, tzinfo=ZoneInfo("America/Chicago"), fold=1),
        "America/Chicago",
        id="repeated-dst-hour",
    ),
    pytest.param(datetime(2014, 12, 3, 9, tzinfo=UTC), "UTC", id="utc"),
    pytest.param(
        datetime(2014, 12, 3, 9, tzinfo=ZoneInfo("EST")),
        "UTC-05:00",
        id="legacy-abbreviation-zone",
    ),
    pytest.param(
        datetime(1890, 1, 1, tzinfo=ZoneInfo("Singapore")),
        "UTC+06:55:25",
        id="sub-minute-offset",
    ),
]


class TestDatetimeToDatedict:
    @pytest.mark.parametrize(("moment", "label"), DATEDICT_MOMENTS)
    def test_keeps_the_moment_offset_and_zone(self, moment, label):
        result = datetime_to_datedict(moment)
        expected = (int(moment.timestamp()), moment.utcoffset(), label, moment.hour)
        offset = timedelta(seconds=result["utc_offset"])
        assert (result["utime"], offset, result["timezone"], result["hour"]) == expected

    @pytest.mark.parametrize(("moment", "label"), DATEDICT_MOMENTS)
    def test_cast_datetime_reads_it_back(self, moment, label):
        result = cast_datetime(loads(dumps(datetime_to_datedict(moment))))
        assert result is not None
        assert result.timestamp() == moment.timestamp()
        assert result.utcoffset() == moment.utcoffset()

    def test_date_parts_never_change_the_moment(self):
        built = datetime_to_datedict(datetime(2014, 12, 3, 9, tzinfo=UTC))
        assert cast_value(built | {"year": 1999}, CastType.DATE) == date(2014, 12, 3)


DOTDICT_DELETES = [
    pytest.param(
        {"author": "bar", "title": "foo"}, "author", {"title": "foo"}, id="root"
    ),
    pytest.param(
        {"author": {"name": "bar", "url": "x.com"}},
        "author.name",
        {"author": {"url": "x.com"}},
        id="nested",
    ),
    pytest.param(
        {"a": {"b": {"c": 1, "d": 2}}}, "a.b.c", {"a": {"b": {"d": 2}}}, id="deep"
    ),
    pytest.param(
        {"author": "bar", "title": "foo"},
        "AUTHOR",
        {"title": "foo"},
        id="root-case-insensitive",
    ),
    pytest.param(
        {"a": {"b": {"c": 1, "d": 2}}},
        "A.B.C",
        {"a": {"b": {"d": 2}}},
        id="deep-case-insensitive",
    ),
    pytest.param({"author": "bar"}, "missing", {"author": "bar"}, id="missing-root"),
    pytest.param(
        {"author": {"name": "bar"}},
        "author.missing",
        {"author": {"name": "bar"}},
        id="missing-nested-key-noop",
    ),
    pytest.param(
        {"author": {"name": "bar"}},
        "missing.name",
        {"author": {"name": "bar"}},
        id="missing-intermediate-noop",
    ),
    pytest.param({"": 1, "a": 2}, "", {"a": 2}, id="empty-key"),
    pytest.param({"a.b": 1, "a": {"b": 2}}, "a.b", {"a": {"b": 2}}, id="literal"),
    pytest.param({"a": 1}, "a.b", {"a": 1}, id="through-scalar-noop"),
]


DOTDICT_CONTAINS = [
    pytest.param("author.url", False, id="dotted-absent"),
    pytest.param({"subkey": "title"}, False, id="subkey-mapping"),
    pytest.param("AUTHOR.NAME", True, id="dotted-case-insensitive"),
]

MATCH_KEYS = [
    pytest.param(DotDict, "TITLE", "Title", id="dotdict"),
    pytest.param(dict, "Title", "Title", id="exact"),
    pytest.param(dict, "author", None, id="missing"),
]


NESTED_WRITES = [
    pytest.param(methodcaller("set", "a.b.c", 2), id="set"),
    pytest.param(methodcaller("set", "a.b.d", 3), id="set-new"),
    pytest.param(methodcaller("delete", "A.B.C"), id="delete"),
]

EMPTY_KEY_READS = [
    pytest.param(itemgetter(""), 1, id="getitem"),
    pytest.param(methodcaller("get", ""), 1, id="get"),
    pytest.param(dict, {"": 1}, id="dict"),
    pytest.param(repr, "{'': 1}", id="repr"),
]


# Each row: source data, path, expected read (MISSING when absent).
DOTDICT_PATH_READS = [
    pytest.param({"a.b": 1, "a": {"b": 2}}, "a.b", 1, id="literal-key-first"),
    pytest.param({"a": {"0": "x"}}, "a.0", "x", id="digit-key-on-mapping"),
    pytest.param({"a": ["x", "y"]}, "a.1", "y", id="digit-index-on-list"),
    pytest.param({"a": [{"b": 1}, {"b": 2}]}, "a.0", {"b": 1}, id="index-mapping-list"),
    pytest.param({"a": [{"b": 1}, {"B": 2}]}, "a.b", [1, 2], id="projection"),
    pytest.param({"a": [{"b": 1}, 5]}, "a.b", MISSING, id="projection-non-mapping"),
    pytest.param({"a": [[{"b": 1}]]}, "a.b", MISSING, id="projection-nested-list"),
    pytest.param(
        {"a": [{"name": 1}, {"NAME": 2}]}, "a.name", [1, 2], id="projection-long-key"
    ),
    pytest.param({"a": ["x", "y"]}, "a.-1", MISSING, id="negative-index"),
    pytest.param({"a": ["x"]}, "a.3", MISSING, id="index-out-of-range"),
    pytest.param({"a": {"": 1}}, "a.", 1, id="trailing-dot"),
    pytest.param({"a": 1}, "a.", MISSING, id="trailing-dot-on-scalar"),
    pytest.param({"": {"": 1}}, ".", 1, id="dot-only-path"),
]

# Each row: source data, path, value, expected ``asdict()``.
DOTDICT_SETS = [
    pytest.param(
        {"a.b": 1, "a": {"b": 2}}, "a.b", 3, {"a.b": 3, "a": {"b": 2}}, id="literal"
    ),
    pytest.param({"a": 1}, "a.b", 2, {"a": {"b": 2}}, id="replaces-scalar"),
    pytest.param(
        {"A": {"Name": "x"}}, "a.NAME", "y", {"A": {"Name": "y"}}, id="reuses-spelling"
    ),
    pytest.param({}, "a.b.c", 1, {"a": {"b": {"c": 1}}}, id="creates-levels"),
]

DOTDICT_LITERAL_WRITES = [
    pytest.param(lambda d: d.update({"x.y": 1}) or d, id="update"),
    pytest.param(lambda d: d.__setitem__("x.y", 1) or d, id="setitem"),
    pytest.param(lambda d: d | {"x.y": 1}, id="or"),
]


class TestDotDict:
    @pytest.mark.parametrize(("key", "expected"), DOTDICT_CONTAINS)
    def test_contains(self, key, expected):
        d = DotDict({"Title": "foo", "author": {"name": "bar"}})
        assert (key in d) is expected

    @pytest.mark.parametrize(("make", "key", "expected"), MATCH_KEYS)
    def test_match_key_returns_the_stored_spelling(self, make, key, expected):
        assert match_key(make({"Title": 1}), key) == expected

    @pytest.mark.parametrize(("read", "expected"), EMPTY_KEY_READS)
    def test_empty_key_reads_literally(self, read, expected):
        assert read(DotDict({"": 1})) == expected

    def test_empty_key_set(self):
        d = DotDict({"a": 1})
        d[""] = 2
        assert d.asdict() == {"a": 1, "": 2}

    @pytest.mark.parametrize(("source", "key", "expected"), DOTDICT_DELETES)
    def test_delete(self, source, key, expected):
        d = DotDict(source)
        d.delete(key)
        assert d.asdict() == expected

    @pytest.mark.parametrize("nest", [dict, DotDict], ids=["dict", "dotdict"])
    @pytest.mark.parametrize("write", NESTED_WRITES)
    def test_nested_write_leaves_the_source_untouched(self, write, nest):
        typed = {"type": "text", "value": "hi"}
        source = {"a": nest({"b": {"c": 1}}), "v": typed}
        d = DotDict(source)
        write(d)
        assert source == {"a": {"b": {"c": 1}}, "v": {"type": "text", "value": "hi"}}
        assert d["v"] is typed

    @pytest.mark.parametrize(("source", "path", "expected"), DOTDICT_PATH_READS)
    def test_path_read_agrees_across_get_getitem_and_contains(
        self, source, path, expected
    ):
        d = DotDict(source)
        assert d.get(path, MISSING) == expected
        assert (path in d) is (expected is not MISSING)

        if expected is not MISSING:
            assert d[path] == expected

    @pytest.mark.parametrize(("source", "path", "value", "expected"), DOTDICT_SETS)
    def test_set(self, source, path, value, expected):
        d = DotDict(source)
        d.set(path, value)
        assert d.asdict() == expected

    @pytest.mark.parametrize("write", DOTDICT_LITERAL_WRITES)
    def test_literal_writes_keep_dotted_keys(self, write):
        assert write(DotDict({"a": 1})).asdict() == {"a": 1, "x.y": 1}

    def test_constructor_keeps_dotted_keys(self):
        assert list(DotDict({"x.y": 1}, **{"z.w": 2})) == ["x.y", "z.w"]

    def test_pop_never_follows_a_path(self):
        d = DotDict({"a": {"b": 1}, "c.d": 2})
        assert (d.pop("a.b", None), d.pop("C.D")) == (None, 2)

        with pytest.raises(KeyError):
            d.pop("a.b")

    def test_asdict_converts_nested_dotdicts_and_keeps_spelling(self):
        d = DotDict({"Rows": [DotDict({"Name": 1})]})
        assert d.asdict() == {"Rows": [{"Name": 1}]}

    def test_eq_is_caseless(self):
        assert DotDict({"Straße": 1}) == {"STRASSE": 1}

    def test_nested_read_returns_the_stored_object(self):
        nested = {"b": 1}
        assert DotDict({"a": nested})["a"] is nested

    def test_set_leaves_aliases_untouched(self):
        nested = {"b": 1}
        d: DotDict[object] = DotDict({"a": nested})
        alias = d.copy()
        d.set("a.b", 2)
        assert (nested, alias["a"], d["a"]) == ({"b": 1}, {"b": 1}, {"b": 2})

    def test_typed_value_shaped_business_data_reads_literally(self):
        detail = {"type": "text/html", "value": "<b>hi</b>"}
        assert DotDict({"summary_detail": detail}).asdict() == {
            "summary_detail": detail
        }

    def test_dot_only_key_keeps_the_empty_key(self):
        assert DotDict({"": 1, ".": 2}).asdict() == {"": 1, ".": 2}

    def test_get_does_not_read_through_a_scalar(self):
        assert DotDict({"a": {"b": 1}}).get("a.b.z", MISSING) is MISSING

    def test_contains_does_not_read_through_a_scalar(self):
        assert "a.b" not in DotDict({"a": 1})

    def test_numeric_string_key_reads_literally(self):
        assert DotDict({"2020": "x"}).get("2020") == "x"

    def test_key_lookup_is_caseless(self):
        assert DotDict({"Straße": 1}).get("STRASSE") == 1

    def test_del_missing_key_raises(self):
        with pytest.raises(KeyError):
            del DotDict({"a": {"b": 1}})["a.b"]

    def test_getitem_does_not_read_through_a_scalar(self):
        with pytest.raises(KeyError):
            DotDict({"a": 1})["a.b"]


GET_SKIPS = [
    pytest.param({"field": "content"}, SKIP_ITEM, False, id="field-present"),
    pytest.param({"field": "content"}, {}, True, id="field-missing"),
    pytest.param(
        {"field": "content"},
        {"content": "none available"},
        False,
        id="field-follows-presence-not-text",
    ),
    pytest.param({"field": "content"}, {"content": 0}, False, id="field-falsy-value"),
    pytest.param({"field": "content", "include": True}, SKIP_ITEM, True, id="include"),
    pytest.param(
        {"field": "content", "include": True},
        {"content": ""},
        True,
        id="include-falsy-value",
    ),
    pytest.param({"field": "content", "text": None}, SKIP_ITEM, False, id="null-text"),
    pytest.param({"field": "content", "text": 0}, SKIP_ITEM, False, id="zero-text"),
    pytest.param({"field": "content", "text": ""}, SKIP_ITEM, True, id="empty-text"),
    pytest.param(
        {"field": "content", "text": "other"}, SKIP_ITEM, False, id="no-match"
    ),
    pytest.param(
        {"field": "content", "text": "other", "include": True},
        SKIP_ITEM,
        True,
        id="include-no-match",
    ),
    pytest.param({"field": ""}, {"x": 1}, True, id="empty-field-missing"),
    pytest.param(
        {"field": "", "text": "some"},
        {"": "Some content"},
        True,
        id="empty-field-text-match",
    ),
]


class TestGetSkip:
    @pytest.mark.parametrize(("skip_if", "item", "expected"), GET_SKIPS)
    def test_get_skip(self, skip_if, item, expected):
        assert get_skip(item, skip_if) is expected


ANY2DICT_LISTS = [
    pytest.param([{"a": 1}, None, {"b": 0}], None, None, id="list-skips-null"),
    pytest.param('[{"a": 1}, null, {"b": 0}]', "json", None, id="json-array"),
    pytest.param('{"x": [{"a": 1}, {"b": 0}]}', "json", "x", id="json-path"),
]

LARGE_JSON_DOCUMENTS = [
    pytest.param(LARGE_JSON_RECORDS, "", id="array"),
    pytest.param({"x": LARGE_JSON_RECORDS}, "x", id="array-at-path"),
    pytest.param({"x": {"records": LARGE_JSON_RECORDS}}, "x", id="mapping-at-path"),
    pytest.param({"X": LARGE_JSON_RECORDS}, "x", id="case-insensitive-path"),
]

JSON_WITHOUT_RECORDS = [
    pytest.param("5", None, "document is the scalar 5", id="number"),
    pytest.param("true", None, "document is the scalar true", id="boolean"),
    pytest.param(
        '{"x": null}', "x", "value at 'x' is the scalar null", id="null-at-path"
    ),
    pytest.param('{"x": 1}', "y", "no value at 'y'", id="missing-path"),
    pytest.param('{"x": [1]}', "x.item", "no value at 'x.item'", id="item-path"),
    pytest.param('[{"x": 1}]', "x", "no value at 'x'", id="path-into-list"),
    pytest.param("{", None, "ERROR", id="malformed"),
]

JSON_READERS = [
    pytest.param(str, id="str"),
    pytest.param(StringIO, id="file"),
    pytest.param(
        lambda text: BytesIO(text.encode()), id="streamed", marks=pytest.mark.perf
    ),
]

STREAMED_JSON_SOURCES = [
    pytest.param(lambda url: Fetch(url, binary=True), True, id="fetched-file"),
    pytest.param(lambda url: Fetch(url, binary=False), False, id="fetched-text"),
    pytest.param(lambda url: HTTPResponse(body=BytesIO(b"[]")), True, id="http-body"),
    pytest.param(lambda url: StringIO("[]"), False, id="text"),
]
CASE_DUPLICATE_READERS = [
    pytest.param(str, [{"a": 2}], id="in-memory-takes-the-last"),
    pytest.param(lambda text: BytesIO(text.encode()), [{"a": 1}], id="streamed-first"),
]


class TestAny2dict:
    def test_any2dict_strips_xhtml_namespace_from_keys(self):
        url = get_path("capnorth.xml")

        with Fetch(url, binary=True) as f:
            result = next(any2dict(f))
            assert sorted(result) == [
                "code",
                "identifier",
                "info",
                "msgType",
                "scope",
                "sender",
                "sent",
                "status",
            ]

            assert sorted(cast("dict", result.get("info"))) == [
                "area",
                "category",
                "certainty",
                "description",
                "expires",
                "headline",
                "parameter",
                "severity",
                "urgency",
            ]

    @pytest.mark.parametrize(("content", "ext", "path"), ANY2DICT_LISTS)
    def test_any2dict_yields_list_entries(self, content, ext, path):
        result = list(any2dict(content, ext=ext, path=path))
        assert result == [{"a": 1}, {"b": 0}]

    @pytest.mark.perf
    @pytest.mark.parametrize("source", [BytesIO, ForwardOnly])
    @pytest.mark.parametrize(("document", "path"), LARGE_JSON_DOCUMENTS)
    def test_large_json_streams_the_same_records(self, source, document, path):
        text = dumps(document)
        assert len(text) >= STREAMING_THRESHOLD
        streamed = list(any2dict(source(text.encode()), ext="json", path=path))
        assert streamed == list(any2dict(text, ext="json", path=path))

    @pytest.mark.parametrize("read", JSON_READERS)
    @pytest.mark.parametrize(("content", "path", "match"), JSON_WITHOUT_RECORDS)
    def test_any2dict_warns_on_json_without_records(
        self, streamed_json, riko_warnings, read, content, path, match
    ):
        assert list(any2dict(read(content), ext="json", path=path)) == []

        assert match in riko_warnings.text

    @pytest.mark.parametrize(("build", "streams"), STREAMED_JSON_SOURCES)
    def test_only_binary_sources_stream_json(self, streamed_json, build, streams):
        with build(get_path("gigs.json")) as source:
            assert (documents._get_ijson_source(source) is not None) is streams

    def test_a_small_seekable_source_is_parsed_in_memory(self):
        with Fetch(get_path("gigs.json"), binary=True) as f:
            assert documents._get_ijson_source(f) is None

    @pytest.mark.parametrize(("read", "expected"), CASE_DUPLICATE_READERS)
    def test_case_duplicate_keys_pick_a_branch_specific_value(
        self, streamed_json, read, expected
    ):
        records = any2dict(read(CASE_DUPLICATE_JSON), ext="json", path="x")
        assert list(records) == expected

    def test_any2dict_wraps_leaf_xml_root(self):
        assert list(any2dict(StringIO("<a>hi</a>"), ext="xml")) == [{"content": "hi"}]

    def test_any2dict_yields_a_dotdict_as_a_plain_dict(self):
        result = list(any2dict(DotDict({"a": {"b": 1}})))
        assert result == [{"a": {"b": 1}}]
        assert type(result[0]) is dict


class TestXmlParser:
    def test_xml_parser_does_not_resolve_entities(self):
        """
        Prevent ``XML_PARSER`` from expanding defined entities.

        With ``resolve_entities=False``, the XXE guard leaves ``&xxe;``
        unresolved instead of substituting its declared value.
        """
        etree = pytest.importorskip("lxml.etree")
        payload = b'<!DOCTYPE root [<!ENTITY xxe "SECRET">]><root>&xxe;</root>'
        tree = etree.parse(BytesIO(payload), XML_PARSER)
        assert tree.getroot().text != "SECRET"


AUGMENT_FALLBACKS = [
    pytest.param(
        {
            "content": [{"value": "from content"}],
            "link": "https://example.com/feed-item",
            "title": "fallback title",
        },
        "from content",
        id="from-content",
    ),
    pytest.param(
        {"link": "https://example.com/feed-item", "title": "fallback title"},
        "fallback title",
        id="from-title",
    ),
    pytest.param({"link": "https://example.com/feed-item"}, "", id="empty"),
]

# Each row: the parser entry and the augmented entry's author mapping.
AUGMENT_AUTHORS = [
    pytest.param(
        {"author": "riko", "author_detail": {"name": "riko", "href": "x.com"}},
        {"name": "riko", "uri": "x.com"},
        id="detail",
    ),
    pytest.param({"author": "riko"}, {"name": None, "uri": None}, id="no-detail"),
]


class TestAugmentEntries:
    @pytest.mark.parametrize("parsed", [ParserRSSEntry, FeedParserDict])
    @pytest.mark.parametrize(("entry", "expected"), AUGMENT_FALLBACKS)
    def test_augment_entries_fallbacks(self, parsed, entry, expected):
        """Feed-entry augmentation fallbacks from ``riko.rss.feeds``."""
        item: dict[str, object] = dict(next(augment_entries([parsed(entry)])))
        assert item.get("summary") == expected
        assert item.get("description") == expected

    @pytest.mark.parametrize(("entry", "expected"), AUGMENT_AUTHORS)
    def test_augment_entries_nests_the_author(self, entry, expected):
        """The author detail nests under ``author``; ``dc:creator`` keeps the name."""
        item: dict[str, object] = dict(next(augment_entries([ParserRSSEntry(entry)])))
        assert item["author"] == expected
        assert item["dc:creator"] == "riko"
        assert "author.name" not in item

    def test_augment_entries_parses_date_the_parser_could_not(self):
        """A present-but-``None`` parsed date falls back to the raw date string."""
        raw = cast(
            "ParserRSSEntry",
            {
                "link": "https://example.com/feed-item",
                "published": "May 11, 2012 10:01:00 EST",
                "published_parsed": None,
                "updated": "May 12, 2012 08:30:00 EST",
                "updated_parsed": None,
            },
        )
        item: dict[str, object] = dict(next(augment_entries([raw])))

        for key in ("pubDate", "published_parsed", "y:published"):
            value = item.get(key)
            assert isinstance(value, struct_time), key
            assert value[:5] == (2012, 5, 11, 10, 1)

        updated = item.get("updated_parsed")
        assert isinstance(updated, struct_time)
        assert updated[:5] == (2012, 5, 12, 8, 30)


class TestResolveDate:
    def test_resolve_date_skips_blank_and_unparseable_values(self, riko_warnings):
        """A blank or unparseable candidate never raises; the next key is tried."""
        raw = cast(
            "ParserRSSEntry",
            {
                "published_parsed": None,
                "published": "not a date",
                "updated_parsed": None,
                "updated": "",
                "created": "2021-03-04",
            },
        )
        keys = ("published_parsed", "published", "updated_parsed", "updated")

        assert resolve_date(raw, *keys) is None

        assert [r.getMessage() for r in riko_warnings.records] == [
            "skipping unparseable published date 'not a date'"
        ]
        stamp = resolve_date(raw, *keys, "created")
        assert isinstance(stamp, struct_time)
        assert stamp[:3] == (2021, 3, 4)

    @pytest.mark.filterwarnings("error::DeprecationWarning")
    def test_resolve_date_does_not_trigger_feedparser_updated_fallback(self):
        """Asking a feedparser entry for a missing ``updated`` key stays silent."""
        raw = FeedParserDict({"published": "2020-01-02", "published_parsed": None})
        entry = cast("ParserRSSEntry", raw)
        keys = ("updated_parsed", "updated", "published_parsed", "published")
        stamp = resolve_date(entry, *keys)
        assert isinstance(stamp, struct_time)
        assert stamp[:3] == (2020, 1, 2)
        item = dict(next(augment_entries([entry])))
        assert item["updated_parsed"] == stamp


# Each row: the items, the position options, and the option the error names.
UNINDEXABLE_ITEMS = [
    pytest.param([1], {"cmp_pos": 0}, "cmp_pos=0", id="compare-position"),
    pytest.param([1], {"arg_pos": 0}, "arg_pos=0", id="argument-position"),
    pytest.param([1], {"cmp_pos": 0, "arg_pos": 0}, "cmp_pos=0", id="same-position"),
    pytest.param([1], {"cmp_pos": 0, "arg_pos": 1}, "cmp_pos=0", id="both-positions"),
]


class TestGenNonNull:
    def test_a_position_then_an_attribute_selects_a_field(self):
        items = [(SimpleNamespace(n=1),), (SimpleNamespace(n=None),)]
        selected = gen_non_null(items, cmp_pos=0, cmp_attr="n", arg_pos=0, arg_attr="n")
        assert list(selected) == [1]

    def test_positions_skip_a_none_item(self):
        items = [("a", 1), None, ("b", None)]
        assert list(gen_non_null(items, cmp_pos=1, arg_pos=0)) == ["a"]

    @pytest.mark.parametrize(("items", "positions", "match"), UNINDEXABLE_ITEMS)
    def test_an_unindexable_item_raises(self, items, positions, match):
        with pytest.raises(TypeError, match=match):
            list(gen_non_null(items, **positions))


DESCENDANT_CASES = [
    pytest.param("a", {"a": {"b"}, "b": {"c"}}, frozenset({"b", "c"}), id="transitive"),
    pytest.param("b", {"a": {"b"}}, frozenset(), id="referenced-only-node"),
    pytest.param("a", {"a": {"b"}, "b": {"a"}}, frozenset({"b"}), id="cycle"),
]


class TestGraph:
    @pytest.mark.parametrize(("node", "graph", "expected"), DESCENDANT_CASES)
    def test_descendants(self, node, graph, expected):
        assert descendants(graph, node) == expected

    def test_cyclic_nodes_accepts_a_frozen_graph(self):
        graph = freeze({"a": {"b"}, "b": {"a"}, "c": set()})
        assert isinstance(graph, FrozenDict)
        assert sorted(cyclic_nodes(graph)) == ["a", "b"]

    def test_topological_sort_key_orders_ready_nodes(self):
        graph = {"a": {"c"}, "b": {"c"}, "c": set()}
        ordered = topological_sort(graph, key=lambda node: node != "b")
        assert ordered == [("b",), ("a",), ("c",)]

    def test_graph_order_ignores_hash_seed(self, hash_seed_probes):
        expected = [
            "[('c',), ('a', 'b')]",
            "[('e',), ('a',), ('g',), ('f',), ('d',), ('c',), ('b',)]",
            "[('A',), ('C',), ('B',), ('D',), ('E',)]",
        ]
        assert all(probes["orders"] == expected for probes in hash_seed_probes.values())

    def test_descendants_rejects_unknown_node(self):
        with pytest.raises(KeyError):
            descendants({"a": {"b"}}, "c")

    def test_native_topological_sort_raises_on_a_cycle(self):
        with pytest.raises(CycleError):
            native_topological_sort({"a": {"b"}, "b": {"a"}})


class TestWorkflowIndex:
    def test_graph_index_derives_on_first_use(self, monkeypatch) -> None:
        calls: list[str] = []

        def counting(graph: FrozenSetMapping, source: str) -> frozenset[str]:
            calls.append(source)
            return descendants(graph, source)

        monkeypatch.setattr(workflow_types, "descendants", counting)
        edge = WorkflowEdge("a", "b", "out", "in")
        outputs = {"default": Endpoint("b", "out")}
        index = WorkflowIndex(["a", "b"], [edge], outputs)

        assert index.cyclic == ()
        assert index.order == ("a", "b")
        assert calls == []
        assert index.required["default"] == ("a", "b")
        assert len(calls) == 1
        assert index == WorkflowIndex(["a", "b"], [edge], outputs)

    def test_only_a_default_port_edge_closes_a_node_to_a_seed(self) -> None:
        edges = (
            StreamEdge(Endpoint("a", "out"), Endpoint("named", "in:count")),
            StreamEdge(Endpoint("b", "out"), Endpoint("positional", "in:1")),
            StreamEdge(Endpoint("c", "out"), Endpoint("default", "in")),
        )
        ids = ["a", "b", "c", "named", "positional", "default"]
        nodes = [ModuleNode(id=node_id, name="hash") for node_id in ids]
        index = build_workflow(nodes, edges=edges).index

        assert [node_id for node_id in ids if index.is_open(node_id)] == ids[:-1]


ENV_OVERRIDES = [
    pytest.param("RIKO_NODE_THREADS", "-1", "node_threads", 40, id="int-below-min"),
    pytest.param("RIKO_NODE_THREADS", "many", "node_threads", 40, id="int-malformed"),
    pytest.param("RIKO_CONCURRENCY_LIMIT", "0", "concurrency_limit", 16, id="limit-0"),
    pytest.param("RIKO_DISCOVERY_TIMEOUT", "0", "discovery_timeout", 10, id="disc-0"),
    pytest.param(
        "RIKO_STREAMING_THRESHOLD", "-5", "streaming_threshold", 1024**2, id="neg-int"
    ),
    pytest.param("RIKO_FETCH_TIMEOUT", "2.5", "fetch_timeout", 2.5, id="fetch"),
    pytest.param("RIKO_FETCH_TIMEOUT", "-1", "fetch_timeout", 30.0, id="fetch-neg"),
    pytest.param("RIKO_FETCH_TIMEOUT", "0", "fetch_timeout", 30.0, id="fetch-0"),
    pytest.param("RIKO_BENCHMARK_DELAY", "0", "benchmark_delay", 0.0, id="delay-0"),
    pytest.param("RIKO_BENCHMARK_WORKERS", "2", "benchmark_workers", 2, id="workers"),
    pytest.param(
        "RIKO_PARSED_DATE_CACHE_SIZE",
        "0",
        "parsed_date_cache_size",
        1024,
        id="int-zero",
    ),
    pytest.param(
        "RIKO_PARSED_DATE_CACHE_SIZE",
        "inf",
        "parsed_date_cache_size",
        inf,
        id="cache-inf",
    ),
    pytest.param(
        "RIKO_STRICT_CHECK_CACHE_SIZE",
        "2.5",
        "strict_check_cache_size",
        512,
        id="cache-fraction",
    ),
    pytest.param(
        "RIKO_RETURN_KINDS_CACHE_SIZE",
        "0",
        "return_kinds_cache_size",
        256,
        id="return-kinds-zero",
    ),
    pytest.param("RIKO_SHUTDOWN_TIMEOUT", "inf", "shutdown_timeout", inf, id="inf"),
    pytest.param("RIKO_SHUTDOWN_TIMEOUT", "-1", "shutdown_timeout", 30.0, id="neg"),
    pytest.param("RIKO_SHUTDOWN_TIMEOUT", "nan", "shutdown_timeout", 30.0, id="nan"),
    pytest.param("RIKO_SHUTDOWN_TIMEOUT", "soon", "shutdown_timeout", 30.0, id="bad"),
    pytest.param("RIKO_ENCODING", "bogus", "encoding", "utf-8", id="encoding-unknown"),
    pytest.param("RIKO_ENCODING", "latin-1", "encoding", "latin-1", id="encoding"),
    pytest.param("RIKO_BRANCH_BUFFER", "64", "branch_buffer", 64, id="branch-buffer"),
    pytest.param("RIKO_BRANCH_BUFFER", "0", "branch_buffer", 1024, id="branch-0"),
    pytest.param("RIKO_BRANCH_BUFFER", "x", "branch_buffer", 1024, id="branch-bad"),
    pytest.param("RIKO_BRANCH_BUFFER", "2.5", "branch_buffer", 1024, id="branch-2.5"),
    pytest.param("RIKO_BRANCH_BUFFER", "inf", "branch_buffer", inf, id="branch-inf"),
]


class TestLoadSettings:
    @pytest.mark.parametrize(("key", "raw", "name", "expected"), ENV_OVERRIDES)
    def test_env_override_or_default(self, key, raw, name, expected) -> None:
        value = getattr(load_settings({key: raw}), name)
        assert (value, type(value)) == (expected, type(expected))


class _SlottedClose:
    __slots__ = ()

    def close(self) -> None:
        pass


class _Plain:
    pass


def _gen_one():
    yield 1


def _with_close() -> _Plain:
    plain = _Plain()
    plain.close = lambda: None  # pyright: ignore[reportAttributeAccessIssue]
    return plain


class _SlottedNeedsArg:
    __slots__ = ()

    def close(self, how: str) -> None:
        pass


class _SlottedGetattr:
    __slots__ = ()

    def __getattr__(self, name: str) -> object:
        raise AttributeError(name)


class _SlottedStaticClose:
    __slots__ = ()

    @staticmethod
    def close() -> None:
        pass


# Values whose protocol verdict is remembered per type, or checked in full each time.
STRICT_CHECKS = [
    pytest.param(_gen_one, SyncClosable, id="generator"),
    pytest.param(_gen_one, AsyncClosable, id="generator-async"),
    pytest.param(_SlottedClose, SyncClosable, id="slotted"),
    pytest.param(_SlottedNeedsArg, SyncClosable, id="slotted-wrong-signature"),
    pytest.param(_SlottedStaticClose, SyncClosable, id="slotted-static"),
    pytest.param(_SlottedGetattr, SyncClosable, id="slotted-getattr"),
    pytest.param(_with_close, SyncClosable, id="instance-close"),
    pytest.param(_Plain, SyncClosable, id="plain"),
    pytest.param(DotDict, SyncClosable, id="dotdict"),
]


class TestIsinstanceStrict:
    @pytest.mark.parametrize(("make", "protocol"), STRICT_CHECKS)
    def test_a_remembered_strict_verdict_matches_the_full_check(
        self, make, protocol
    ) -> None:
        values = (make(), make())
        expected = [_check_strict_protocol(v, protocol) for v in values]
        assert [isinstance_strict(v, protocol) for v in values] == expected
        assert [isinstance_strict(v, protocol) for v in values] == expected

    def test_an_instance_level_close_is_checked_on_each_instance(self) -> None:
        plain, closing = _Plain(), _with_close()
        verdicts = [isinstance_strict(v, SyncClosable) for v in (plain, closing)]
        reversed_verdicts = [
            isinstance_strict(v, SyncClosable) for v in (closing, plain)
        ]
        assert (verdicts, reversed_verdicts) == ([False, True], [True, False])


# Whether a value has a sync closer; only a value that defines ``close`` is checked.
STATIC_CLOSERS = [
    pytest.param(DotDict, False, id="dotdict"),
    pytest.param(_Plain, False, id="plain"),
    pytest.param(_with_close, True, id="instance-close"),
]


class TestGetSyncCloser:
    @pytest.mark.parametrize(("make", "closes"), STATIC_CLOSERS)
    def test_a_close_neither_type_nor_instance_defines_skips_the_protocol_check(
        self, monkeypatch, make, closes
    ) -> None:
        checked = []

        def spy(obj: object, protocol: type, *methods: str) -> bool:
            checked.append(obj)
            return _check_strict_protocol(obj, protocol, *methods)

        monkeypatch.setattr(guards, "_check_strict_protocol", spy)
        closer = get_sync_closer(make())
        assert (closer is not None, bool(checked)) == (closes, closes)


class _SlottedAsyncClose:
    __slots__ = ()

    async def close(self) -> None:
        pass


async def _aclose_plain() -> None:
    pass


def _with_async_close() -> _Plain:
    plain = _Plain()
    plain.close = _aclose_plain  # pyright: ignore[reportAttributeAccessIssue]
    return plain


class TestGetAsyncCloser:
    def test_an_async_close_is_found_per_type_and_per_instance(self) -> None:
        closers = (
            get_async_closer(_SlottedAsyncClose()),
            get_async_closer(_with_async_close()),
            get_async_closer(_Plain()),
        )
        assert [closer is None for closer in closers] == [False, False, True]


class TestRequireGuards:
    @pytest.mark.parametrize(("require", "value"), _INVALID)
    def test_document_error_is_the_default(self, require, value):
        with pytest.raises(InvalidPipelineError, match="field"):
            require(value, "field")

    @pytest.mark.parametrize(("require", "value"), [*_INVALID, (require_binding, 1)])
    def test_caller_can_pick_the_error(self, require, value):
        with pytest.raises(ValueError, match="field"):
            require(value, "field", error=ValueError)


_UNSUPPORTED_FORMS = [
    pytest.param(list[str], "is not a class, TypedDict, or Literal", id="one"),
    pytest.param(
        list[str] | dict[str, int],
        "are not classes, TypedDicts, or Literals",
        id="every-one-named",
    ),
    pytest.param(
        _UnavailableAlias,
        "alias _UnavailableAlias refers to a name that is not available at runtime",
        id="unavailable-alias",
    ),
]


class _Point(TypedDict):
    x: int


# Each row: the form, its error name, the error raised, a value that doesn't fit.
_FORM_REJECTIONS = [
    pytest.param(
        _Point,
        None,
        InvalidPipelineError,
        {"y": 1},
        r"unknown _Point key\(s\): \['y'\]",
        id="typeddict-unknown-key",
    ),
    pytest.param(
        _Coord,
        None,
        TypeError,
        1.5,
        r"_Coord must be of type int \| str \| mapping, not float",
        id="alias-union-wrong-type",
    ),
    pytest.param(
        Literal["a", "b"],
        "mode",
        InvalidPipelineError,
        "c",
        "mode: 'c'. Expected one of a, b",
        id="literal-unknown-value",
    ),
    pytest.param(
        int,
        None,
        InvalidPipelineError,
        "1",
        "must be of type int, not str",
        id="lone-class-wrong-type",
    ),
    pytest.param(
        Literal[1],
        None,
        InvalidPipelineError,
        True,
        "Expected one of 1",
        id="literal-matched-by-type",
    ),
    pytest.param(
        int | Literal["auto"],
        "limit",
        InvalidPipelineError,
        "all",
        "'auto', not str",
        id="mixed-union-lists-literals",
    ),
]


class TestRequireFromForm:
    def test_a_union_passes_any_class_member(self):
        assert require_from_form(int | str)("a") == "a"

    def test_a_mixed_union_passes_a_literal_value(self):
        assert require_from_form(int | Literal["auto"])("auto") == "auto"

    @pytest.mark.parametrize(("form", "match"), _UNSUPPORTED_FORMS)
    def test_an_unsupported_form_raises_when_built(self, form, match):
        with pytest.raises(TypeError, match=match):
            require_from_form(form)

    @pytest.mark.parametrize(
        ("form", "what", "error", "value", "match"), _FORM_REJECTIONS
    )
    def test_a_value_outside_the_form_raises(self, form, what, error, value, match):
        with pytest.raises(error, match=match):
            require_from_form(form, what, error=error)(value)


class TestRequireEnum:
    @pytest.mark.parametrize("value", [None, "bogus"])
    def test_require_enum_defaults_to_the_document_error(self, value):
        with pytest.raises(InvalidPipelineError, match="WriteMode"):
            require_enum(WriteMode, value)

    def test_require_enum_lists_the_accepted_values(self):
        with pytest.raises(ValueError, match="'bogus'") as excinfo:
            require_enum(Executor, "bogus", error=ValueError)

        assert all(name in str(excinfo.value) for name in Executor)


STR_REJECTIONS = [
    pytest.param(["id", ""], "non-empty", id="empty"),
    pytest.param(["id", "id"], "duplicate", id="duplicate"),
    pytest.param(["a", 1], "non-empty strings", id="mixed"),
    pytest.param([None], "non-empty strings", id="none"),
    pytest.param(42, "string or iterable", id="non-iterable"),
]


class TestNormalizeStrs:
    @pytest.mark.parametrize(("value", "match"), STR_REJECTIONS)
    def test_rejects(self, value, match):
        with pytest.raises(InvalidPipelineError, match=match):
            normalize_strs(value)


def _runtime_record() -> type:
    # This module postpones annotations, so build a record whose ClassVar is an
    # evaluated annotation rather than a string.
    tag = ("tag", ClassVar[str], dataclass_field(default="point"))
    return make_dataclass(
        "_RuntimeRecord", [tag, ("x", int, dataclass_field(default=0))]
    )


class TestFieldNames:
    def test_field_names_includes_classvar_for_attrs_and_dataclass(self):
        assert "family" in field_names(EdgeBase)
        assert "family" in field_names(WriteNode)
        assert field_names(_runtime_record()) == frozenset({"tag", "x"})
        assert "family" not in field_names(Endpoint)


class Partial(TypedDict, total=False):
    kept: Required[BasicValue]
    loose: Sequence[BasicValue]


class Whole(TypedDict):
    plain: BasicValue
    dropped: NotRequired[BasicValue]
    qualified: typing.NotRequired[Sequence[BasicValue]]


class Inherited(Partial):
    added: BasicValue


class TestTypedDictKeys:
    def test_qualifiers_found_without_resolving_annotations(self):
        assert typed_dict_keys(Partial) == (frozenset({"kept"}), frozenset({"loose"}))
        assert typed_dict_keys(Whole) == (
            frozenset({"plain"}),
            frozenset({"dropped", "qualified"}),
        )

    def test_inherited_keys_keep_each_class_totality(self):
        assert typed_dict_keys(Inherited) == (
            frozenset({"kept", "added"}),
            frozenset({"loose"}),
        )

    def test_shipped_typed_dict_qualifiers_are_honored(self):
        assert typed_dict_keys(PipeModule)[0] == {"id", "type", "conf"}
        assert typed_dict_keys(Embed) == (
            frozenset({"conf", "name"}),
            frozenset({"id"}),
        )

    def test_rejects_a_plain_class(self):
        with pytest.raises(TypeError, match="is not a TypedDict"):
            typed_dict_keys(dict)

    def test_required_qualifier_is_enforced(self):
        require = require_from_typed_dict(PipeModule)

        with pytest.raises(
            InvalidPipelineError, match=r"missing PipeModule key\(s\): \['conf'\]"
        ):
            require({"id": "a", "type": "fetch"})


class TestLogging:
    """Every riko logger shares one configuration and follows one level knob."""

    def test_get_logger_reuses_the_named_logger(self):
        logger = get_logger("riko.modules.fetch")
        handlers = len(logger.handlers)
        assert get_logger("riko.modules.fetch") is logger
        assert len(logger.handlers) == handlers

    def test_default_level_is_warning(self):
        assert get_logger("riko.tests.default").getEffectiveLevel() == WARNING

    @pytest.mark.usefixtures("riko_level")
    def test_set_log_level_reaches_every_logger(self):
        before = get_logger("riko.tests.before")
        set_log_level(ERROR)
        after = get_logger("riko.tests.after")
        assert before.getEffectiveLevel() == ERROR
        assert after.getEffectiveLevel() == ERROR


ERRORS = [
    pytest.param(errors.RikoError(), id="riko"),
    pytest.param(errors.PipelineError("plain"), id="pipeline"),
    pytest.param(errors.InvalidPipelineError("bad"), id="invalid"),
    pytest.param(errors.EmptyPipelineError(), id="empty"),
    pytest.param(
        errors.PipelineStateError("closed", "read", subject="run"), id="state"
    ),
    pytest.param(
        errors.UnsupportedModuleError("trunkate", "why", candidates=iter(["truncate"])),
        id="module",
    ),
    pytest.param(errors.UnsupportedWorkflowError("pipe_x", "gone"), id="workflow"),
    pytest.param(errors.UnsupportedTargetError("ftp"), id="target"),
    pytest.param(errors.ReceiverUnavailableError("alerts"), id="receiver"),
    pytest.param(errors.DuplicateReceiverError("alerts"), id="duplicate"),
    pytest.param(errors.IdentityEncodingError(set), id="encoding"),
    pytest.param(errors.CyclicIdentityError(), id="cyclic"),
]


class TestRikoError:
    @pytest.mark.parametrize("error", ERRORS)
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_round_trip_keeps_message_and_attributes(self, error, round_trip):
        copied = round_trip(error)
        assert type(copied) is type(error)
        assert str(copied) == str(error)
        assert vars(copied) == vars(error)
