# DotDict parsing gameplan

It reduces accidental interpretation because only two-element sequences qualify. But
this is still structurally ambiguous:

```python
["active", "text"]
```

could be:

* a Riko typed value sequence;
* an ordinary two-value business list.

So the guard reduces collisions but does not eliminate them.

The risk depends on where it is called:

```python
resolve_conf(conf=...)
```

is a safe context because the caller has declared the object to be configuration.

```python
DotDict(record).get(...)
```

is still risky because the caller may be reading arbitrary business data.

## Recommended implementation

Keep the sequence recognition, but make it precise and invoke it only during
configuration parsing:

```python
type ValueSeq = tuple[BasicValue, BasicValue]


def parse_value_seq(val: object) -> ValueSeq | None:
    if not isinstance(val, (list, tuple)) or len(val) != 2:
        return None

    first, second = val

    if not (isinstance(first, BasicValueType) and isinstance(second, BasicValueType)):
        return None

    return first, second
```

Then:

```python
def resolve_conf(...):
    if value_seq := parse_value_seq(conf):
        ...
```

Built state (R4L.build, 2026-12-01): no sequence form landed. The old stand-ins
(`is_value_seq` and `is_mapping_seq` in `riko/base/_guards.py`) were deleted with the
old `DotDict` path walker, their only consumer, and `resolve_conf` recognizes a typed
value only as a `{"type", "value"}` mapping. `parse_value_seq` stays a sketch for a
caller that needs the sequence form.

## Is expressing types in plain text valuable enough?

Yes, as a configuration interchange format.

No, as an implicit interpretation rule for arbitrary DotDict values.

The best design is:

* Keep the typed-value representation
* Move its interpretation to configuration parsing
* Make ordinary DotDict access literal

## Recommended boundary

Scheduled as R4L in [implementation-sequence.md](implementation-sequence.md) (after
M1, before R4E; 2026-11-05).

DotDict should handle:

* nested paths
* case-insensitive keys
* literal retrieval (reads return stored data; no separate raw method)
* defaults
* ordinary mapping behavior

Case-insensitive keys casefold rather than lowercase, so `"STRASSE"` finds a stored
`"Straße"`. `group_by(ignore_case=True)` in `riko/modules/_sortutils.py` (the `regex`
module groups its rules by field name with it) moved to casefold in the same change so
rule grouping keeps matching DotDict lookups. Data-value comparisons (the `join`
module's `lower` option, `filter`'s `contains`/`doesnotcontain`) already casefold
(2026-11-30). The former strict xfail
`tests/internal/test_parsing.py::TestDotDict::test_path_read_agrees_across_get_getitem_and_contains[caseless-key]`
is now a regression test row (R4L.build).

`resolve_conf()` (`riko/parsing/config.py`) should handle:

* typed values
* terminal references
* subkeys
* casting
* dynamic configuration
* configuration-specific keys (`type`/`value`, `terminal`, `subkey`, matched
  case-insensitively)

## Decisions (R4L.build, 2026-12-01)

* **No raw read method.** `DotDict` is literal, so `d[key]`, `in`, and `get` already
  return stored data: each reads the stored key first and follows a dotted path only
  when no key has that exact name. A `get_raw` beside them would duplicate `get`.
* **Path-aware trio, literal everything else.** `get`/`set`/`delete` address a dotted
  path (`set` and `delete` copy each mapping, list, or tuple they write through, so
  aliases stay unchanged); item assignment, `del`, `pop`, the constructor, `update`,
  and `|` treat the key literally. `DotDict.from_paths(pairs)` builds a `DotDict` by
  `set`ting each pair in order, so later pairs win; `itembuilder` uses it.
* **`resolve_conf` keeps its name.** It reads subkeys from the item and takes values
  from named input streams, so it resolves against context (the verb table's
  `resolve`), rather than parsing a representation. It is the one recursive walk that
  interprets typed values, terminal references, subkeys, and casting.
* **Terminal references reuse `Terminal`.** The test is `is_terminal_ref` with its
  `TERMINAL_KEY`, beside the existing `Terminal` TypedDict and `is_type_value` in
  `riko/types/modules.py`; no separate `TerminalRef` type or `resolve_terminal`
  function (`resolve_conf` takes the stream's next value inline). The old terminal
  helpers left `riko/base/_sentinels.py`, which keeps only `MISSING` and `StreamState`.
* **No compatibility mode.** A scan of the 34 v1 workflow fixtures found no typed or
  terminal mapping outside `conf`, so phase 4 below is not built.
* **Casefolded store.** `DotDict` stays a `CaseInsensitiveDict` subclass (the
  `is_mapping` fast path depends on it) but keys its store by `casefold()`;
  `group_by(ignore_case=True)` and streamed JSON paths casefold with it.
  * Follow-up: the conf keys `type`/`value`, `terminal`, and `subkey` matched
    case-insensitively through one helper, `casefold_keys` in
    `riko/base/_funcutils.py`, which `resolve_conf`, `conf_is_dynamic`, the execution
    planner, and workflow loading all called. Two later slices followed from it:
    * R4L.base-move (landed 2026-12-04): `DotDict` and `match_key` live in
      `riko/base/_dotdict.py`. They interpret no configuration, their runtime
      dependencies are `requests`' `CaseInsensitiveDict` and `riko.base` modules, and
      their `riko.types` imports are under `TYPE_CHECKING`, so execution planning and
      workflow loading may now import them. The move changed no behavior;
      `casefold_keys` stays until R4L.casefold-retire.
    * R4L.casefold-retire (landed 2026-12-04): `casefold_keys` is gone. A `DotDict`
      can't match a plain folded `dict` per item: for one 2-key conf mapping, the
      reads `resolve_conf` makes (build, `get("subkey")`, `"terminal" in`,
      `is_type_value`) cost 0.51 µs through `casefold_keys`, 2.03 µs through
      `DotDict`, and 1.52 µs with inlined `get`/`__contains__` fast paths
      (2026-12-04), because every `DotDict` read is a Python call. So conf keys are
      lowercased once when a module is prepared, by `normalize_conf` in
      `riko/parsing/config.py` (`PreparedModule.normalized_conf`), and
      `conf_is_dynamic` and `resolve_conf` take only its `NormalizedConf` result
      (a `NewType`, so the type checker rejects raw conf) and read it with no
      per-item folding. Code that reads conf case-insensitively uses `DotDict` (the
      execution planner's reference scan, migration's `_get_conf_value`); code that
      produces canonical keys lowercases them (`normalize_conf`, the input `type`
      in `migrate_input_conf`), since `DotDict.asdict` keeps the given spelling.
      `parse_pipedef` rejects non-string conf keys. The transform is `str.lower`,
      not `casefold`: `build_conf`'s defaults merge and `Objectify` lowercase, so
      casefolding would stop a `Straße` conf key from overriding a `straße` default.
      A dynamic per-item conf parse went from 12.4 to 5.4 µs (prepare plus the first
      item: 14.3 → 15.2 µs). `DotDict.__eq__` keeps an inline `casefold` (its store
      is casefolded), since comparing against non-string keys must return `False`
      rather than raise. The typed entry over a private recursion adds one
      single-use helper chain (`resolve_conf -> _resolve -> _cast_conf_arg`), so the
      helpers ceiling went from 5 to 6 (user ruling 2026-12-04).
    * R4L.fast-construction (landed 2026-12-04): `_store` is a plain `dict` built in
      one step by `_build_store` (`None`, exact `dict` inline, `DotDict` store copy,
      one `is_mapping`, iterable of pairs, then a `keys()` object as `dict.update`
      reads one), shared by `__init__` and `update`. The
      `requests` stubs declare `_store` as `OrderedDict` and `__init__` also accepts
      `Item`, whose values are wider than `VT`, so the one assignment carries a
      `reportIncompatibleVariableOverride, reportArgumentType` ignore (dropping
      `| Item` instead breaks 11 call sites). `is_mapping` gained an exact-type
      fast fail (`_NON_MAPPING_TYPES`) ahead of its `CaseInsensitiveDict`/`Mapping`
      check; moving `CaseInsensitiveDict` behind the ABC nearly doubled the cost of a
      `DotDict` argument (268 → 491 ns), so it stays in the second check. Measured
      against the previous build, in µs per call: from a dict, 2-key 1.31 → 0.64 and
      20-key 4.79 → 2.27; from a `DotDict`, 20-key 2.11 → 0.50; empty 0.92 → 0.35.
* **Non-recursive value type.** `DotDict[VT]` keeps a plain `VT`; nested levels are
  stored as given and read back as the stored object, which leaves two casts in
  `riko/base/_dotdict.py` (ten before).

History (measured before the rewrite, kept for context): the old nested read re-wrapped
every level in a fresh `DotDict`, so `asdict()` on a 20-key item built 71 `DotDict`s
(2026-10-15), configuration resolution cost 72 µs for a three-field typed rule conf
with 164 `is_mapping` checks per parse (2026-10-20), and `itembuilder`'s
`DotDict(item).asdict()` was 21.6 of 44.7 µs per item (2026-11-18). The rewrite builds
no `DotDict` in `asdict()` and resolves configuration in one walk; these numbers have
not been re-measured.

Conceptually, configuration is read literally and then resolved:

```python
url = resolve_conf(item, conf["URL"])
```

Business data remains literal:

```python
item = DotDict({"type": "currency", "value": 100})

assert item.get("type") == "currency"
assert item.get("value") == 100
```

Configuration is interpreted explicitly:

```python
conf = {"type": "url", "value": "example.com/feed"}

assert resolve_conf(conf=conf) == "http://example.com/feed"
```

## Practical migration without breaking legacy pipelines

The plan ran in four phases; R4L.build took phases 1–3 in one change and dropped
phase 4 (see "Decisions" above).

### Phase 1: distinguish raw and configuration access

Planned as a separate raw read (`get_raw`, preferred over a `parse=False` flag because
call sites read more clearly). Built instead by making every read literal, so no raw
method exists: configuration code passes what it read to `resolve_conf`.

### Phase 2: move typed parsing into resolve_conf

Every internal read that interpreted configuration now reads the value literally and
calls:

```python
resolve_conf(item, conf)
```

No legacy-behavior warning shipped: nothing outside configuration is interpreted.

### Phase 3: make DotDict literal by default

`DotDict.get()` returns stored data and `resolve_conf()` interprets riko
configuration.

### Phase 4: optionally retain compatibility mode

Planned for loading old Yahoo Pipes definitions, either as a `DotDict` flag or,
preferably, at the workflow boundary
(`migrate_v1_to_v2(..., legacy_typed_values=True)`), so compatibility stays scoped to
migrated `PipeDef`s (pipe definitions) rather than spreading across all runtime data.
Not built: the fixture scan found nothing it would cover.

---

## Connector configuration implication

The same boundary applies to promoted source and protocol adapters:

* connector configuration is parsed explicitly before execution;
* response records, email bodies, API payloads, database rows, and broker messages
  remain literal business data;
* a two-element list received from an external system is never interpreted as a typed
  Riko value merely because it resembles legacy configuration syntax;
* credential references and URI options use typed parsed configuration objects;
* compatibility parsing is limited to migrated serialized `PipeDef`s.

This requirement is especially important for JSON, CKAN, Prometheus, OpenAPI, and mail
payloads, where arbitrary arrays are normal data.

### Known instance: typed-value-shaped business data on module output

Triaged 2026-10-14. Feed entries carry fields shaped like a typed value, e.g.
feedparser's `summary_detail = {"type": "text/html", "value": "<b>hi</b>"}`. Before
R4L.build, `DotDict` read paths (`[]`, `get`, `asdict`) treated that as configuration
and collapsed it to `"<b>hi</b>"`, so any processor run over the entry rewrote the field
on output, whether or not it touched it. The "literal DotDict access" boundary above
fixed this in R4L.build; the former strict xfail
`TestDotDict::test_typed_value_shaped_business_data_reads_literally` in
`tests/internal/test_parsing.py` is now its regression test.

### Known instance: keys made only of dots alias the empty key

Triaged 2026-10-31. The old key parser stripped trailing dots, so `"."` and `".."`
parsed to `[""]` and `"a."` to `["a"]`. `d["."] = 5` stored a literal `"."` key that
`d["."]` then could not read (`KeyError: ''`), `DotDict({"": 1}).get(".")` returned `1`,
and `update`'s subkey-precedence skip turned `"."` into a skip of `""`, so
`DotDict({"": 1, ".": 2})` dropped the `""` key; only the exact empty string `""` was
read literally.
R4L.build replaced the key grammar with a plain `path.split(".")` (`"."` is the path
`("", "")`, `"a."` is `("a", "")`) and stores every key literally; the former strict
xfail `TestDotDict::test_dot_only_key_keeps_the_empty_key` in
`tests/internal/test_parsing.py` is now its regression test.

### Known instance: a path past a scalar returns the scalar

Triaged 2026-10-31. `DotDict({"a": {"b": 1}}).get("a.b.z")` returned `1`: the old value
parser returned any non-`None` value for a leftover key instead of the default, so a
path that ran past a scalar read as the scalar. Streamed JSON in `any2dict` reports the
same path as missing; both branches yield no records, so only the warning differs. The
2026-11-11 deep audit found the sibling reads do the same one level past the scalar:
`DotDict({"a": 1})["a.b"]` returned `1` (it should raise `KeyError`) and
`"a.b" in DotDict({"a": 1})` was `True`, so `in` disagreed with the `KeyError` that `[]`
owes. R4L.build fixed all three (a path past a scalar is missing, and `[]`, `in`, and
`get` share one lookup); the former strict xfails are now the
`TestDotDict::test_path_read_agrees_across_get_getitem_and_contains[no-read-through-nested-scalar]`
and
`TestDotDict::test_path_read_agrees_across_get_getitem_and_contains[no-read-through-scalar]`
rows in `tests/internal/test_parsing.py`, each checking all three.

### Known instance: keys that differ only in case resolve to different duplicates

Triaged 2026-11-01. `DotDict` casefolds keys (lowercased them before R4L.build) as it
builds its store, so of two keys
that differ only in case the last one wins, as in Python's `dict`; streamed JSON in
`any2dict` matches the first `map_key` event and cannot see a later duplicate without
buffering the whole object. The two branches therefore read `{"X": …, "x": …}`
differently. Accepted as a documented difference: the characterization rows
`TestAny2dict::test_case_duplicate_keys_pick_a_branch_specific_value` in
`tests/internal/test_parsing.py` pin each branch's current pick so a change in either
shows up. Exact duplicate keys in fetched JSON (`any2dict`, `cast` with `JSON`,
`exchangerate`) keep the last value on both branches, as `json.loads` does; only
workflow documents reject them (audit 2026-11-01, accepted: the streamed branch cannot
see a later duplicate without buffering the object).

### Known instance: a numeric-string key reads as a sequence index

Triaged 2026-11-03 (repo audit). `DotDict.get` ran `int(k)` on every path segment, so a
key such as `"2020"` was taken as a sequence index: `DotDict({"2020": "x"}).get("2020")`
returned `None` while `["2020"]` returned `"x"`. Every module that read a field through
`get` then saw the field as missing: `rename` deleted it and never re-added it, `uniq`
kept only the first item, `filter` and `subelement` yielded nothing, `sort` was a no-op.
R4L.build reads the stored key first and indexes only a list or tuple with an
all-ASCII-digit segment; the former strict xfail is now the
`TestDotDict::test_path_read_agrees_across_get_getitem_and_contains[numeric-string-key-literal]`
row in `tests/internal/test_parsing.py`.

### Known instance: data-derived keys containing dots nest on module output

Triaged 2026-11-05. Module output was stored through `DotDict`, which parsed `.` in a
key as a path, so a key built from a field *value* nested wherever the value held a dot:
`count` with `count_key: "title"` over `"riko pt. 1"` yielded `{"riko pt": {" 1": 1}}`.
Static, author-written keys are unaffected. PR #63's local repair (a `set_literal` write
plus a literal-first `__getitem__`) was declined because it changed every `DotDict` read
ahead of this boundary. R4L.build made every write literal except `set`/`delete`; the
former strict xfail
`tests/public/test_modules.py::TestCount::test_count_key_values_containing_dots_stay_literal`
is now its regression test.
