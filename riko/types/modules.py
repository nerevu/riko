"""Static config contracts for the built-in modules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from time import struct_time
from typing import (
    TYPE_CHECKING,
    Final,
    Literal,
    NotRequired,
    Required,
    TypedDict,
    TypeGuard,
)

from attrs import define, field
from requests.structures import CaseInsensitiveDict

from riko.base._config import BUILTIN_PROVIDER, SINK_NAMES, Limit
from riko.base._funcutils import map_keys, map_values
from riko.base._guards import is_dataclass_inst, is_known_sequence, is_mapping
from riko.base._recordutils import normalize_keys, serialize_dataclass
from riko.base._require_guards import require_from_form
from riko.base._strutils import replacer

from ._pipedef import CountValues

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from re import Pattern, RegexFlag

    from riko.base._require_guards import TypeRequire

    from ._enums import (
        CastType,
        FeedTypeLike,
        FmtLike,
        LocationType,
        SortableCastType,
        UserAgentLike,
    )
    from ._frozendict import FrozenConf
    from ._io import PathLike
    from ._scalars import BasicValue
    from ._workflow import InputRef
    from ._wrappers import Func

# Shared
type ModuleType = Literal["operator", "processor", "splitter"]
type ModuleCategory = Literal["sink", "source", "transform"]
type ModuleClass = Literal["Sinks", "Sources", "Transforms"]

type ModuleSubtype = Literal[
    "aggregator", "composer", "source", "transformer", "splitter"
]

type ModuleSubtypes = frozenset[ModuleSubtype]
type Inference = tuple[OperatorReturnKind, str | None]

type AnyModuleRawConf = (
    CountRawConf
    | CsvRawConf
    | CurrencyFormatRawConf
    | DateFormatRawConf
    | ExchangeRateRawConf
    | FeedAutoDiscoveryRawConf
    | FetchRawConf
    | FetchDataRawConf
    | FetchPageRawConf
    | FetchSiteFeedRawConf
    | FetchTableRawConf
    | FetchTextRawConf
    | FilterRawConf
    | GeolocateRawConf
    | InputRawConf
    | ItemBuilderRawConf
    | JoinRawConf
    | ReceiveRawConf
    | RefindRawConf
    | RegexRawConf
    | RenameRawConf
    | RssItemBuilderRawConf
    | SendRawConf
    | SimpleMathRawConf
    | SlugifyRawConf
    | SortRawConf
    | SplitRawConf
    | StrconcatRawConf
    | StrfindRawConf
    | StrReplaceRawConf
    | StrTransformRawConf
    | SubelementRawConf
    | SubstrRawConf
    | SumRawConf
    | TailRawConf
    | TimeoutRawConf
    | TokenizerRawConf
    | TruncateRawConf
    | TypecastRawConf
    # | UdfRawConf
    | UniqRawConf
    | UrlBuilderRawConf
    | UrlParseRawConf
    | XpathFetchPageRawConf
)

# General
type OptionValues = bool | str | CountValues

type ConfValues = (
    BasicValue
    | InputRef
    | ParsedParam
    | bool
    | float
    | int
    | Literal["and", "or"]
    | list[ParsedParam]
    | list[str]
    | str
    | None
)

type AnyConfRule = (
    FindConfRule
    | FilterConfRule
    | RegexConfRule
    | RenameConfRule
    | SortConfRule
    | StrReplaceConfRule
    | StrTransformConfRule
)

type AnyModuleConf = (
    AggregateConf
    | CountConf
    | CsvConf
    | CurrencyFormatConf
    | DateFormatConf
    | ExchangeRateConf
    | FeedAutoDiscoveryConf
    | FetchConf
    | FetchDataConf
    | FetchPageConf
    | FetchSiteFeedConf
    | FetchTableConf
    | FetchTextConf
    | FilterConf
    | GeolocateConf
    | InputConf
    | ItemBuilderConf
    | JoinConf
    | ReceiveConf
    | RefindConf
    | RegexConf
    | RenameConf
    | RssItemBuilderConf
    | SendConf
    | SimpleMathConf
    | SlugifyConf
    | SortConf
    | SplitConf
    | StrconcatConf
    | StrfindConf
    | StrReplaceConf
    | StrTransformConf
    | SubelementConf
    | SubstrConf
    | SumConf
    | TailConf
    | TimeoutConf
    | TokenizerConf
    | TruncateConf
    | TypecastConf
    | UdfConf
    | UniqConf
    | UrlBuilderConf
    | UrlParseConf
    | WriteConf
    | XpathFetchPageConf
)

type Conf = AnyModuleConf | AnyModuleRawConf
type MaybeFrozenConf = Conf | FrozenConf

TERMINAL_KEY: Final = "terminal"


class OperatorReturnKind(StrEnum):
    STREAM = "stream"
    NONSTREAM = "nonstream"
    UNKNOWN = "unknown"


class InferenceSource(StrEnum):
    ANNOTATION = "annotation"
    GENERATOR = "generator"
    AST = "ast"


@dataclass(frozen=True, slots=True)
class ReturnInference:
    kind: OperatorReturnKind
    source: InferenceSource | None
    reason: str = ""


def get_module_provider(name: str) -> str:
    """
    Gets the provider/namespace a module name belongs to.

    Args:
        name: The module name.

    Returns:
        The first dotted segment of a qualified name, or ``"riko"`` (the built-in
        provider) for an unqualified name.

    Examples:
        >>> get_module_provider("fetch")
        'riko'
        >>> get_module_provider("example.lookup")
        'example'
        >>> get_module_provider("microsoft.autopilot.ensure")
        'microsoft'

    """
    prefix, dot, _ = name.partition(".")
    return prefix if dot else BUILTIN_PROVIDER


@define(frozen=True, slots=True, kw_only=True)
class ModuleMetadata:
    """
    The discovery facts a module declares: its kind, capabilities, and pipes.

    Attributes:
        name: The module's registered name.
        type: The runtime module type.
        subtype: The primary subtype the module runs as.
        subtypes: Every subtype the module can run as.
        pollable: Whether the module can be polled for new items.
        loopable: Whether the module can run per item inside a loop.
        has_sync: Whether the module has a sync pipe.
        has_async: Whether the module has an async pipe.

    Examples:
        >>> metadata = ModuleMetadata(
        ...     name="count",
        ...     type="operator",
        ...     subtype="aggregator",
        ...     subtypes=("aggregator", "composer"),
        ...     pollable=False,
        ...     loopable=False,
        ...     has_sync=True,
        ...     has_async=True,
        ... )
        >>> metadata.category, metadata.supports("composer")
        ('transform', True)

    """

    name: str
    type: ModuleType
    subtype: ModuleSubtype
    subtypes: ModuleSubtypes = field(converter=frozenset)
    pollable: bool
    loopable: bool
    has_sync: bool
    has_async: bool

    @property
    def provider(self) -> str:
        """
        The module's namespace.

        The first dotted segment of its name, or the built-in provider for an
        unqualified name.
        """
        return get_module_provider(self.name)

    @property
    def category(self) -> ModuleCategory:
        """
        The module's user-facing discovery category.

        Based on data-flow role, not the runtime module type: ``"sink"`` for a sink,
        ``"source"`` for a source subtype, ``"transform"`` otherwise.
        """
        if self.name in SINK_NAMES:
            result: ModuleCategory = "sink"
        elif self.subtype == "source":
            result = "source"
        else:
            result = "transform"

        return result

    def supports(self, subtype: ModuleSubtype) -> bool:
        """
        Reports whether the module can run as ``subtype``.

        Args:
            subtype: The subtype to check.

        Returns:
            True if ``subtype`` is one of the module's subtypes.

        """
        return subtype in self.subtypes


class ConfArg(TypedDict):
    type: str
    value: int | str | bool | InputRef


class Terminal(TypedDict):
    terminal: str
    type: str
    path: NotRequired[str]


class Subkey(TypedDict):
    subkey: str
    type: str


Value = ConfArg | Terminal | Subkey


class Param(TypedDict):
    key: ConfArg
    value: Value


class Skip(TypedDict, total=False):
    field: Required[str]
    text: str
    op: Literal["intersection", "contains", "search"]
    include: bool


class ObjconfParam:
    key: str
    value: str


class ParsedParam(TypedDict):
    key: str
    value: str


class RegexRule(TypedDict):
    count: Literal[1, 0]
    field: str
    flags: int | RegexFlag
    match: Pattern[str]
    replace: str
    series: bool


# Raw
class FetchRawConf(TypedDict):
    url: Value | list[Value]
    offline: NotRequired[Value]
    user_agent: NotRequired[Value]


class InputRawConf(TypedDict, total=False):
    name: ConfArg
    prompt: ConfArg
    type: ConfArg
    debug: ConfArg
    default: ConfArg
    test: ConfArg
    param: Param | Sequence[Param]
    position: ConfArg
    input_key: ConfArg


class SortRawRule(TypedDict, total=False):
    field: Required[Value]
    dir: Value
    type: str
    default: Value


class SortRawConf(TypedDict):
    rule: SortRawRule | list[SortRawRule]


class TailRawConf(TypedDict):
    count: Value


class ItemBuilderRawConf(TypedDict):
    attrs: Param | list[Param]


class RssItemBuilderRawConf(TypedDict, total=False):
    author: Value
    description: Value
    guid: Value
    link: Value
    mediaContentHeight: Value
    mediaContentType: Value
    mediaContentURL: Value
    mediaContentWidth: Value
    mediaThumbHeight: Value
    mediaThumbURL: Value
    mediaThumbWidth: Value
    pubdate: Value
    title: Value


class CountRawConf(TypedDict, total=False):
    count_key: Value


class CsvRawConf(TypedDict):
    url: Value | list[Value]
    delimiter: NotRequired[Value]
    quotechar: NotRequired[Value]
    encoding: NotRequired[Value]
    has_header: NotRequired[Value]
    skip_rows: NotRequired[Value]
    sanitize: NotRequired[Value]
    dedupe: NotRequired[Value]
    col_names: NotRequired[Value | list[Value]]
    other_sep: NotRequired[Value]
    user_agent: NotRequired[Value]


class CurrencyFormatRawConf(TypedDict, total=False):
    currency: Value
    locale: Value
    clean: Value


class DateFormatRawConf(TypedDict, total=False):
    format: Value
    timezone: Value


class ExchangeRateRawConf(TypedDict, total=False):
    url: Value | list[Value]
    param: Value
    currency: Value
    memoize: Value
    precision: Value
    user_agent: Value
    verbose: Value


class FeedAutoDiscoveryRawConf(TypedDict):
    url: Value | list[Value]
    strict: NotRequired[Value]
    sort: NotRequired[Value]
    link_type: NotRequired[Value | list[Value]]
    user_agent: NotRequired[Value]


class FetchDataRawConf(TypedDict):
    url: Value | list[Value]
    path: NotRequired[Value]
    html5: NotRequired[Value]
    user_agent: NotRequired[Value]


class FetchPageRawConf(TypedDict):
    url: Value | list[Value]
    start: NotRequired[Value]
    end: NotRequired[Value]
    token: NotRequired[Value]
    detag: NotRequired[Value]
    user_agent: NotRequired[Value]


class FetchSiteFeedRawConf(TypedDict):
    url: Value | list[Value]
    user_agent: NotRequired[Value]


class FetchTableRawConf(TypedDict):
    url: Value | list[Value]
    delimiter: NotRequired[Value]
    quotechar: NotRequired[Value]
    encoding: NotRequired[Value]
    has_header: NotRequired[Value]
    skip_rows: NotRequired[Value]
    sanitize: NotRequired[Value]
    dedupe: NotRequired[Value]
    col_names: NotRequired[Value]
    user_agent: NotRequired[Value]


class FetchTextRawConf(TypedDict):
    url: Value | list[Value]
    encoding: NotRequired[Value]
    strip_bom: NotRequired[Value]
    user_agent: NotRequired[Value]


class FilterRawRule(TypedDict):
    field: Value
    op: Value
    value: Value


class FilterRawConf(TypedDict):
    rule: FilterRawRule | list[FilterRawRule]
    combine: NotRequired[Value]
    permit: NotRequired[Value]
    stop: NotRequired[Value]


class GeolocateRawConf(TypedDict, total=False):
    type: Value


class JoinRawConf(TypedDict, total=False):
    join_key: Value
    other_join_key: Value
    lower: Value


class ReceiveRawConf(TypedDict):
    name: Value
    wait: NotRequired[Value]
    max_wait: NotRequired[Value]
    max_len: NotRequired[Value]


class FindRawRule(TypedDict):
    find: Value
    location: NotRequired[Value]
    param: NotRequired[Value]


class RefindRawConf(TypedDict):
    rule: FindRawRule | list[FindRawRule]


class RegexRawRule(TypedDict, total=False):
    count: Value
    field: Value
    flags: Value
    match: Value
    replace: Value
    series: Value
    singlelinematch: Value
    casematch: Value


class RegexRawConf(TypedDict):
    rule: RegexRawRule | list[RegexRawRule]
    default: NotRequired[dict[str, Value]]


class RenameRawRule(TypedDict):
    field: Value
    newval: NotRequired[Value]
    copy: NotRequired[Value]


class RenameRawConf(TypedDict):
    rule: RenameRawRule | list[RenameRawRule]


class SendRawConf(TypedDict):
    max_wait: NotRequired[Value]


class SimpleMathRawConf(TypedDict):
    other: Value
    op: Value


class SlugifyRawConf(TypedDict, total=False):
    separator: Value


class SplitRawConf(TypedDict, total=False):
    splits: ConfArg
    isolate: ConfArg


class StrconcatRawConf(TypedDict):
    part: Value | list[Value]


class StrfindRawConf(TypedDict):
    rule: FindRawRule | list[FindRawRule]


class StrReplaceRawRule(TypedDict):
    find: Value
    replace: Value
    param: NotRequired[Value]


class StrReplaceRawConf(TypedDict):
    rule: StrReplaceRawRule | list[StrReplaceRawRule]


class StrTransformRawRule(TypedDict):
    transform: Value
    args: NotRequired[Value]


class StrTransformRawConf(TypedDict):
    rule: StrTransformRawRule | list[StrTransformRawRule]


class SubelementRawConf(TypedDict):
    path: Value
    token_key: NotRequired[Value]


class SubstrRawConf(TypedDict, total=False):
    start: Value
    length: Value


class SumRawConf(TypedDict, total=False):
    sum_key: Value
    group_key: Value


class TimeoutRawConf(TypedDict, total=False):
    days: Value
    seconds: Value
    microseconds: Value
    milliseconds: Value
    minutes: Value
    hours: Value
    weeks: Value


class TokenizerRawConf(TypedDict, total=False):
    delimiter: Value
    dedupe: Value
    sort: Value
    token_key: Value


class TruncateRawConf(TypedDict, total=False):
    count: Value
    start: Value


class TypecastRawConf(TypedDict, total=False):
    type: Value


class UniqRawConf(TypedDict, total=False):
    uniq_key: Value
    limit: Value


class UrlBuilderRawConf(TypedDict, total=False):
    base: Value
    ext: Value
    path: Value | list[Value]
    param: Param | list[Param]


class UrlParseRawConf(TypedDict, total=False):
    normalize_key: Value


class XpathFetchPageRawConf(TypedDict):
    url: Value | list[Value]
    xpath: NotRequired[Value]
    html5: NotRequired[Value]
    user_agent: NotRequired[Value]


# Parsed
# Rules
@dataclass
class FilterConfRule:
    field: str
    op: Literal[
        "contains",
        "doesnotcontain",
        "matches",
        "is",
        "isnot",
        "truthy",
        "falsy",
        "greater",
        "less",
        "after",
        "before",
        "atleast",
        "atmost",
    ]
    value: BasicValue


@dataclass
class SortConfRule:
    field: str = "content"
    dir: Literal["asc", "desc"] = "asc"
    cast: bool = False  # Not implemented
    type: SortableCastType | None = None
    default: BasicValue | None = None


@dataclass
class RegexConfRule:
    field: str
    match: str
    casematch: bool | None = None
    singlelinematch: bool | None = None
    seriesmatch: bool = True
    replace: str = ""
    nativereplace: bool = False


@dataclass
class FindConfRule:
    find: str
    location: Literal["before", "after", "at"] = "before"
    param: Literal["first", "last"] = "first"


@dataclass
class RenameConfRule:
    field: str
    newval: str | None = None
    copy: bool = False


@dataclass
class StrReplaceConfRule:
    find: str
    replace: str
    param: Literal["first", "last", "every"] = "every"


@dataclass
class StrTransformConfRule:
    transform: Literal[
        "capitalize",
        "lower",
        "upper",
        "swapcase",
        "title",
        "strip",
        "rstrip",
        "lstrip",
        "zfill",
        "replace",
        "count",
        "find",
    ]
    args: BasicValue | Sequence[BasicValue] = ""


# Confs
class SortConf(TypedDict):
    rule: NotRequired[SortConfRule | list[SortConfRule]]


class InputConf(TypedDict, total=False):
    type: CastType
    prompt: str
    default: str
    test: bool
    input_key: str


class FetchConf(TypedDict, total=False):
    url: str
    encoding: str
    user_agent: UserAgentLike


class TailConf(TypedDict):
    count: int


class ItemBuilderConf(TypedDict):
    attrs: ParsedParam | Sequence[ParsedParam]


class RssItemBuilderConf(TypedDict, total=False):
    author: str
    description: str
    guid: str
    link: str
    mediaContentHeight: str
    mediaContentType: str
    mediaContentURL: str
    mediaContentWidth: str
    mediaThumbHeight: str
    mediaThumbURL: str
    mediaThumbWidth: str
    pubDate: str
    title: str


class AggregateConf(TypedDict):
    func: Func[object]


class CountConf(TypedDict, total=False):
    count_key: str | None


class CsvConf(TypedDict, total=False):
    url: Required[str]
    encoding: str
    col_names: NotRequired[Sequence[str] | None]
    delimiter: str
    quotechar: str
    has_header: bool
    skip_rows: int
    dedupe: bool
    sanitize: bool
    user_agent: UserAgentLike


class CurrencyFormatConf(TypedDict, total=False):
    currency: str
    locale: str
    clean: bool


class DateFormatConf(TypedDict, total=False):
    format: str


class ExchangeRateConf(TypedDict, total=False):
    url: str
    param: dict[str, str]
    currency: str
    encoding: str
    memoize: bool
    precision: int
    user_agent: UserAgentLike
    verbose: bool


class FeedAutoDiscoveryConf(TypedDict, total=False):
    url: Required[str]
    strict: bool
    sort: bool
    link_type: FeedTypeLike | list[FeedTypeLike]
    user_agent: UserAgentLike


class FetchDataConf(TypedDict):
    url: str
    encoding: NotRequired[str]
    path: NotRequired[str]
    html5: NotRequired[bool]
    user_agent: NotRequired[UserAgentLike]


class FetchPageConf(TypedDict, total=False):
    url: Required[str]
    encoding: NotRequired[str]
    start: NotRequired[str]
    end: NotRequired[str]
    token: NotRequired[str]
    detag: bool
    user_agent: UserAgentLike


class FetchSiteFeedConf(TypedDict):
    url: str
    user_agent: NotRequired[UserAgentLike]


class FetchTableConf(CsvConf, total=False):
    sanitize: bool


class FetchTextConf(TypedDict, total=False):
    url: Required[str]
    encoding: str
    strip_bom: bool
    user_agent: UserAgentLike


class FilterConf(TypedDict, total=False):
    rule: Required[FilterConfRule | list[FilterConfRule]]
    combine: Literal["and", "or"]
    permit: NotRequired[bool]
    stop: NotRequired[bool]


class GeolocateConf(TypedDict):
    type: NotRequired[LocationType]


class JoinConf(TypedDict, total=False):
    join_key: str | None
    other_join_key: str | None
    lower: bool


class ReceiveConf(TypedDict, total=False):
    name: str
    wait: int | float
    max_wait: int | float
    max_len: int


class RefindConf(TypedDict):
    rule: FindConfRule | list[FindConfRule]


class RegexConf(TypedDict, total=False):
    rule: Required[RegexConfRule | list[RegexConfRule]]
    default: dict[str, str]


class RenameConf(TypedDict):
    rule: RenameConfRule | list[RenameConfRule]


class SendConf(TypedDict, total=False):
    max_wait: int | float


class SimpleMathConf(TypedDict):
    other: int | float
    op: Literal[
        "add", "subtract", "multiply", "divide", "floor", "modulo", "power", "mean"
    ]


class SlugifyConf(TypedDict, total=False):
    separator: str


class SplitConf(TypedDict, total=False):
    splits: int
    isolate: bool


class StrconcatConf(TypedDict):
    part: str | Subkey | Terminal | Sequence[str | Subkey | Terminal]


class StrfindConf(TypedDict):
    rule: FindConfRule | list[FindConfRule]


class StrReplaceConf(TypedDict):
    rule: StrReplaceConfRule | list[StrReplaceConfRule]


class StrTransformConf(TypedDict):
    rule: StrTransformConfRule | list[StrTransformConfRule]


class SubelementConf(TypedDict, total=False):
    path: Required[str]
    token_key: str | None


class SubstrConf(TypedDict, total=False):
    start: int
    length: int


class SumConf(TypedDict, total=False):
    sum_key: str
    group_key: str | None


class TimeoutConf(TypedDict, total=False):
    days: int
    seconds: int
    microseconds: int
    milliseconds: int
    minutes: int
    hours: int
    weeks: int


class TokenizerConf(TypedDict, total=False):
    delimiter: str
    dedupe: bool
    sort: bool
    token_key: str


class TruncateConf(TypedDict, total=False):
    count: int
    start: int


class TypecastConf(TypedDict):
    type: NotRequired[CastType]


class UdfConf(TypedDict):
    func: Func[object]


class UniqConf(TypedDict, total=False):
    uniq_key: str
    limit: Limit


class UrlBuilderConf(TypedDict, total=False):
    base: str
    ext: str
    path: str
    param: ParsedParam | list[ParsedParam]


class UrlParseConf(TypedDict, total=False):
    normalize_key: str


class WriteConf(TypedDict, total=False):
    dest: PathLike
    fmt: FmtLike | None
    mode: str


class XpathFetchPageConf(TypedDict, total=False):
    url: Required[str]
    xpath: str
    encoding: str
    html5: bool
    user_agent: UserAgentLike


require_module_conf: TypeRequire[object, AnyModuleConf] = require_from_form(
    AnyModuleConf
)
require_conf: TypeRequire[object, Conf] = require_from_form(Conf)


def is_type_value(val: Mapping[str, object]) -> TypeGuard[ConfArg]:
    return len(val) == 2 and "type" in val and "value" in val


def has_conf_case_variants(value: object) -> bool:
    """
    Reports whether any mapping in ``value`` has keys that lowercase alike.

    Skips a type/value argument's literal ``value``, as ``normalize_conf_case`` does.

    Examples:
        >>> has_conf_case_variants({"a": [{"B": 1, "b": 2}]})
        True
        >>> has_conf_case_variants({"Type": "text", "Value": {"A": 1, "a": 2}})
        False

    """
    if is_mapping(value):
        lowered = normalize_keys(value)
        found = len(lowered) < len(value)

        if not (found or is_type_value(lowered)):
            found = any(map(has_conf_case_variants, lowered.values()))
    elif is_known_sequence(value) and not isinstance(value, struct_time):
        found = any(map(has_conf_case_variants, value))
    else:
        found = False

    return found


def normalize_conf_case(value: object, *, lower: bool = False) -> object:
    """
    Normalizes each mapping in a conf value, at any depth, to one key per lowercase key.

    Keeps the last key per lowercase spelling since a conf is read case-insensitively.
    Keeps a type/value argument's literal ``value`` as given. Dataclasses become
    mappings, and lists and tuples, except ``struct_time``, become lists.

    Keyword Args:
        lower: Whether to lowercase keys before normalizing (default: False).

    Examples:
        >>> conf = {"n": {"Type": "text", "Value": {"A": 1, "a": 2}}, "N": 3, "x": (4,)}
        >>> normalize_conf_case(conf)
        {'N': 3, 'x': [4]}
        >>> normalize_conf_case({"Type": "text", "Value": {"A": 1, "a": 2}}, lower=True)
        {'type': 'text', 'value': {'A': 1, 'a': 2}}

    """
    if is_dataclass_inst(value):
        serialized = serialize_dataclass(value, compact=False)
        normalized: object = normalize_conf_case(serialized, lower=lower)
    elif is_mapping(value):
        folded = CaseInsensitiveDict(map_keys(str, value))
        lowered = dict(folded.lower_items() if lower else folded.items())

        if is_type_value(folded):
            normalized = lowered
        else:
            normalized = map_values(partial(normalize_conf_case, lower=lower), lowered)
    elif is_known_sequence(value) and not isinstance(value, struct_time):
        normalized = [normalize_conf_case(item, lower=lower) for item in value]
    else:
        normalized = value

    return normalized


def is_terminal_ref(
    val: Mapping[str, object], **terminals: object
) -> TypeGuard[Terminal]:
    """
    Checks whether a configuration value references a supplied terminal stream.

    Examples:
        >>> conf = {"terminal": "conf", "type": "text"}
        >>> is_terminal_ref(conf, conf=iter([]))
        True
        >>> is_terminal_ref(conf, other=iter([]))
        False

    """
    if TERMINAL_KEY in val:
        name = replacer(str(val[TERMINAL_KEY]), "")
    else:
        name = None

    return all([name, (len(val) in {2, 3}), name in terminals])


__all__ = [
    "AggregateConf",
    "AnyModuleConf",
    "CountConf",
    "CsvConf",
    "CurrencyFormatConf",
    "DateFormatConf",
    "ExchangeRateConf",
    "FeedAutoDiscoveryConf",
    "FetchConf",
    "FetchDataConf",
    "FetchPageConf",
    "FetchSiteFeedConf",
    "FetchTableConf",
    "FetchTextConf",
    "FilterConf",
    "FilterConfRule",
    "FindConfRule",
    "GeolocateConf",
    "InputConf",
    "ItemBuilderConf",
    "JoinConf",
    "MaybeFrozenConf",
    "ModuleCategory",
    "ModuleClass",
    "ModuleMetadata",
    "ModuleSubtype",
    "ModuleSubtypes",
    "ModuleType",
    "ParsedParam",
    "ReceiveConf",
    "RefindConf",
    "RegexConf",
    "RegexConfRule",
    "RenameConf",
    "RenameConfRule",
    "RssItemBuilderConf",
    "SendConf",
    "SimpleMathConf",
    "SlugifyConf",
    "SortConf",
    "SortConfRule",
    "SplitConf",
    "StrReplaceConf",
    "StrReplaceConfRule",
    "StrTransformConf",
    "StrTransformConfRule",
    "StrconcatConf",
    "StrfindConf",
    "SubelementConf",
    "Subkey",
    "SubstrConf",
    "SumConf",
    "TailConf",
    "Terminal",
    "TimeoutConf",
    "TokenizerConf",
    "TruncateConf",
    "TypecastConf",
    "UdfConf",
    "UniqConf",
    "UrlBuilderConf",
    "UrlParseConf",
    "WriteConf",
    "XpathFetchPageConf",
    "get_module_provider",
]
