# Record & enrichment modules gameplan

## 1. Mission

Promote recurring record transformations into precise named modules and isolate
optional, domain-specific enrichment algorithms from Riko core.

This plan incorporates Shelf milestones 7, 13.6, and 13.7.

## 2. Package boundary

```text
riko core modules
    coalesce
    strtransform
    dropfields
    existing regex and rename

riko-enrichment
    simhash or other near-duplicate detection
    contact extraction
    document extraction
    image transforms
```

A module enters core only when it is dependency-free, broadly useful, deterministic, and
has clear record semantics.

## 3. `coalesce`

```python
flow.coalesce(
    conf={
        "target": "client_email",
        "sources": ["client_email", "client_email_1_drop", "client_email_2_drop"],
        "missing": ["null", "nan", "empty"],
    }
)
```

Rules:

* source order is significant;
* target may be included as the first source;
* missing-value policy is explicit;
* false, zero, and empty containers are not missing unless configured;
* source fields remain unless a later `dropfields` pipe removes them;
* output cardinality is one record per input record.

Do not rely solely on `value != value`; use a tested scalar-missing helper with optional
adapters for frame-library scalar types.

## 4. `strtransform`

One module owns a bounded, enumerated set of string operations:

```python
flow.strtransform(
    conf={
        "field": "client_email",
        "operations": [
            {"name": "strip"},
            {"name": "lower"},
            {"name": "split", "pattern": ";", "index": 0},
        ],
    }
)
```

Initial operations:

```text
strip
lower
upper
casefold
replace
regex_replace
split/select
normalize_whitespace
```

No arbitrary method names or callable imports are accepted from serialized
configuration.

## 5. `dropfields`

```python
flow.dropfields(
    conf={
        "fields": ["temporary"],
        "patterns": [".*_drop$", ".*_additional$"],
        "missing": "ignore",
    }
)
```

This replaces the Shelf proposal to overload `rename` for deletion. Field removal occurs
after any coalesce pipe that consumes staging columns.

## 6. Existing modules

`regex` remains the replacement module for solicitation-ID normalization. `rename`
remains field renaming only. Their docs gain cross-references but no new semantics.

Unowned feature backlog on existing modules (no phase yet):

* `filter`: full containment semantics (`2 in [1, 2, 3]`, `"a" in {"a": 1}`); today
  `contains`/`doesnotcontain` are case-insensitive substring tests only.
* `fetchpage`/`xpathfetchpage`: convert relative links to absolute, drop the closing tag
  when the start token is a stripped HTML tag, and optionally clean HTML with Tidy.
* `currency` option: decided to stay `str` — it arrives as serialized configuration (so
  a `Literal` would be the shape), but enumerating ISO 4217 codes is not worth the
  upkeep.

The `xpathfetchpage` `detag` option and the `regex` match timeout have their own
slices, `xpath-detag` and `regex-timeout` (§11).

Stdlib `re` has no match timeout, and cancelling a task or imposing a per-node deadline
cannot reliably interrupt a running `re` operation, so a thread-level timeout is
insufficient: the match keeps running. The viable options are the third-party `regex`
engine's `timeout=` (preferred: targeted, no process-management infrastructure) or
process isolation that terminates the worker on timeout. No in-suite tripwire: a timed
`join()` detects a hang but cannot end the thread, so the timeout tests run in an
isolated subprocess under a hard external deadline (gameplan audit triage 2026-11-05).

## 6b. `geolocate` — retire the stub lookups

Three of `geolocate`'s four `type` values return **fixed placeholder data**, which
`riko/cast.py` makes plain:

```python
def build_street_address(_: str) -> Location:   # argument ignored
def build_ip_address(_: str) -> IPAddress:      # argument ignored
```

Measured across varied inputs:

| `type` | Behavior |
|---|---|
| `currency` | **Real** — resolves via `CURRENCY_CODES`. |
| `street_address` | Canned. Any input returns the same US record (`"state"`, `"county"`, `"city"`, `"street"`, postal `"61605"`, lat/lon `0.0`). |
| `ip_address` | Canned. Same fixed US record for `8.8.8.8`, `1.1.1.1`, or `not-an-ip`. |
| `coordinates` | Half real — echoes the supplied lat/lon, but `country` is canned, so Tokyo and Sydney both report "United States". |

This is worse than a missing feature: the pipe *succeeds* and yields a plausible
record, so a pipeline built on it looks correct and is silently wrong. The
module's doctest asserted `country == "United States"` for a US street address —
which passed for **any** input, including gibberish.

Decide per lookup, and do not leave the middle ground:

* **`currency`** — keep. It is the only one that works, and it needs no
  dependency. It *consumes* `CURRENCY_CODES`/`LOCATIONS` but does not own them —
  those tables are owned by [reference-data.md](reference-data.md).
* **`coordinates`** — either drop the canned `country` (returning just the
  parsed lat/lon is honest and still useful) or resolve it properly via an
  offline dataset. Echoing coordinates back is a legitimate normalization step;
  the fabricated country is not.
* **`street_address` / `ip_address`** — remove, or move behind an optional
  extra that raises when the backing data is absent (§12.5: *"Optional
  enrichments fail clearly when unavailable"*). Real geocoding means a service
  or a bundled dataset — either way it belongs with the optional enrichments in
  §8/§9, not silently inside a core module.

Removing a `type` value is a breaking change to the public conf surface, so it
is SemVer-gated. Until then the docstrings carry a `Warning:` naming which
lookups are real.

## 6c. Relative dates — settable timezone

`riko.cast.cast_datetime` is the single implementation of relative-date parsing
(shorthands, counted offsets, and the `next`/`last` word forms); `datebuilder`
delegates to it rather than carrying a second, weaker copy.

What remains is that `cast_datetime` timezone should be settable (per call via `conf`,
or per pipeline via `Context`) with UTC as the default.

One zone must govern every form. Today the opt-in `try_local_tz=True` resolves named
days (`now`/`today`/`tomorrow`/`yesterday`) in the host zone, but counted offsets and
`next`/`last` forms (`get_relative_date`) always offset from `dt.now(UTC)`, so under a
non-UTC host `"now"` and `"+1 seconds"` disagree by the host offset (the default
`try_local_tz=False` is consistent: everything is UTC). The settable zone replaces both
`now` computations with one. Tripwire (2026-10-10 naming triage):
`tests/internal/test_values.py::TestCastDatetime::test_relative_offsets_share_the_named_day_zone`.

Library choice (2026-11-10): stdlib aware `datetime` + `zoneinfo` is enough for
conversion (`datetime_to_datedict` is exact across DST folds and unnamed offsets), so no
date library was added for `datebuilder`. The arithmetic the settable zone exposes is in
`get_relative_date`'s sub-day units: `seconds`/`minutes`/`hours` add a `timedelta` to
the aware `now`, which stdlib does on the wall clock, so `+8 hours` from Paris
2023-03-25 22:00 lands on 06:00 instead of 07:00 once `now` carries a `ZoneInfo`. Day
units and larger offset `now.date()` and return a `date`, so DST cannot touch them.
Recommendation: convert to UTC, add, convert back (exact-instant arithmetic in stdlib);
adopt Whenever only if type-enforced naive/aware separation (distinct `Instant` vs
`ZonedDateTime` types, explicit `disambiguate=`) becomes a goal in itself. Whenever
facts as of 2026-11-10: 0.11.0 (2026-10-02) is pre-1.0 but "establishes the 1.0 API";
Rust wheels by default with a pure-Python backend (automatic on PyPy); Python ≥3.10;
`tzdata` only on Windows and `tzlocal` only off macOS/Linux; parsing is ISO 8601 / RFC
3339 / RFC 2822 plus custom patterns only, so it would sit beside `dateutil` (free-form
parsing, `relativedelta` month/year steps), not replace it. Pendulum and Arrow are
weaker on strictness. Abbreviation parsing (`CST`) stays riko's `TZINFOS` policy either
way, since no library can disambiguate it. Tripwire (2026-11-10 audit triage):
`tests/internal/test_values.py::TestCastDatetime::test_sub_day_offsets_count_exact_time_across_dst`.

The host zone is also applied as a fixed offset: `ensure_tzinfo(try_local_tz=True)`
takes `dt.now(UTC).astimezone().tzinfo`, so a date in the other daylight-saving season
gets today's offset (a July date resolved in January is an hour off). The settable zone
must be a real zone resolved at each date. Tripwire (2026-11-01 land triage):
`tests/internal/test_values.py::TestResolveAwareDatetime::test_local_zone_uses_the_dates_own_offset`.

The same setting covers `typecast`'s date/datetime casts (it has no timezone option
today) and the pending `dateformat` timezone setting (strict xfail in
`tests/functional/test_script.py`).

Related backlog: `riko/base/_dateutils.py` builds its abbreviation table from `pytz`
(`pytz>=2019.3` in `pyproject.toml`); replace that with `zoneinfo`/`tzdata` and drop the
dependency. Settle the preferred zone for each ambiguous abbreviation there: since the
2026-10-31 determinism fix, `TZINFOS` picks the alphabetically last zone (`IST` is
Europe/Dublin, `AST` Canada/Atlantic, `EET` Europe/Vilnius, `WAT` Africa/Porto-Novo),
which is stable but not a considered choice.

This is additive, so it is not SemVer-gated.

**Resolved:** the epoch-default half of this section. `CAST_SWITCH["date"]` and
`["datetime"]` now default to `None`, so a miss is detectable, and the two roles
`default` was serving are separated — `def_itemgetter` converts date sort keys to
epoch floats and degrades an uncastable value to `_sortutils.SORT_FILLER` (`-inf`),
which cannot collide with a real date the way the epoch did. A missing field is not
compared at all: `build_sort_key` leads the key with a presence flag, and a rule
`default` opts back into sorting it as a value. `dateformat` guards on `None` and
returns `""`.

## 7. Composition

Do not add public `applys()` or `transform_csv()` abstractions. Users compose named
modules through normal fluent chaining or `WorkflowDocument`s (workflow documents). The
compiler may fuse compatible record transforms later, but fusion must preserve events,
errors, ordering, and module-level observability.

## 8. Near-duplicate detection

Near-duplicate detection is stateful and optional.

```python
flow.simhash(
    conf={
        "field": "title",
        "threshold": 0.85,
        "action": "drop",
        "scope": "execution",
        "max_entries": 100_000,
    }
)
```

Requirements:

* algorithm and package version are recorded in metadata;
* memory is bounded;
* collision and threshold behavior are tested;
* `flag` output identifies a stable matched record ID, not only `_duplicate=True`;
* distributed/global deduplication requires an explicit external index;
* exact `uniq` remains a separate deterministic operator.

The first adapter may use Simhash, but the public module contract must not depend on one
third-party library's object types.

`simhash` stays this plan's module; it is a single-field specialization of the generic
linkage contract in [entity-resolution.md](entity-resolution.md), which owns match
results and review thresholds.

## 9. Contact extraction

Contact extraction is optional enrichment with structured output:

```python
flow.contactextract(
    conf={"field": "content", "assign": "contacts", "types": ["email", "phone"]}
)
```

Missing optional dependencies raise a clear module-unavailable error; they do not
silently return the unchanged item. Extracted values include confidence or provenance
when the underlying implementation provides it. Address extraction is locale-sensitive
and should not be enabled by default.

## 9b. Document extraction

Document extraction turns a fetched body into text: HTML, PDF, and DOCX to plain text,
plus full-article extraction in the style of morss or newspaper (the main content of a
page without its navigation, ads, and boilerplate). It is a named optional module in the
`riko-enrichment` package, never a serialized `postprocess` callable inside a fetch or
HTTP connector.

It consumes the response record a fetch module or HTTP connector yields (body, content
type, final URL) and assigns the extracted text and any title, author, or date metadata
it finds. As in §8 and §9, a missing extra raises a clear module-unavailable error
rather than returning the item unchanged, and the extraction library and version are
recorded in metadata.

## 9c. Image transforms

Image rotate, resize, and skew operations ship in the optional `riko-enrichment`
package, like §8 and §9. The operations are an enumerated set with explicit parameters,
so serialized configuration cannot name arbitrary image-library calls, and a missing
extra raises a clear module-unavailable error.

## 10. Batch behavior

Record implementations land first. Batch implementations may use Arrow or Narwhals
expressions after the batch contract is stable. Record and batch paths must pass the
same golden fixtures.

## 11. Phases

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [user-agent-conf · User agent conf](#11-phases) |  | Complete |
| [missing-value-contracts · Missing-value and string-operation contracts](#11-phases) |  | Planned |
| [record-modules · Record modules](#11-phases) |  | Planned |
| [fluent-stubs · Generated fluent stubs and documentation](#11-phases) |  | Planned |
| [near-duplicates · Optional near-duplicate package](#11-phases) |  | Planned |
| [contact-extraction · Contact extraction](#11-phases) |  | Planned |
| [document-extraction · Document extraction](#11-phases) |  | Planned |
| [image-transforms · Image transforms](#11-phases) |  | Planned |
| [batch-parity · Batch implementations and parity benchmarks](#11-phases) |  | Planned |
| [geolocate-retirement · Geolocate stub retirement](#11-phases) |  | Planned |
| [regex-timeout · Regex match timeout](#11-phases) |  | Planned |
| [xpath-detag · xpathfetchpage detag option](#11-phases) |  | Planned |
<!-- /planning-slices -->

**user-agent-conf: User agent conf.** A `user_agent` conf option on the HTTP-fetching
modules, rejecting custom agents a request cannot send.

**missing-value-contracts: Missing-value and string-operation contracts.** The tested
scalar-missing helper and missing-value policies `coalesce` uses (§3), and the bounded
operation set `strtransform` accepts (§4).

Earlier notes call it E0.

**record-modules: Record modules.** The `coalesce`, `strtransform`, and `dropfields`
record modules, dependency-free in core (§3 to §5).

Earlier notes call it E1.

**fluent-stubs: Generated fluent stubs and documentation.** Generated fluent stubs and
documentation for the new record modules, with cross-references from `regex` and
`rename` (§6).

Earlier notes call it E2.

**near-duplicates: Optional near-duplicate package.** The `simhash` module in the
optional enrichment package, with bounded memory and stable matched-record ids (§8).

Earlier notes call it E3.

**contact-extraction: Contact extraction.** The optional `contactextract` module with
structured output that fails clearly when its dependency is missing (§9).

Earlier notes call it E4.

**document-extraction: Document extraction.** An optional module that turns HTML,
PDF, and DOCX bodies into text and extracts full articles, failing clearly when its
extra is missing (§9b).

**image-transforms: Image transforms.** An optional package of rotate, resize, and skew
operations behind its own extra (§9c).

**batch-parity: Batch implementations and parity benchmarks.** Batch implementations of
the record modules once the batch contract is stable, passing the same golden fixtures
as the record paths (§10).

Earlier notes call it E5.

**geolocate-retirement: Geolocate stub retirement.** Retires or isolates `geolocate`'s
canned lookups; removing a `type` value is SemVer-gated (§6b).

Earlier notes call it E6.

**regex-timeout: Regex match timeout.** Bounds `regex` match time with the third-party
`regex` engine's `timeout=`, tested in an isolated subprocess with no in-suite tripwire
(§6).

**xpath-detag: xpathfetchpage detag option.** A `detag` option on `xpathfetchpage`,
matching `fetchpage`'s.

## 12. Definition of done

1. Core transformation modules are dependency-free.
2. Deletion is not hidden in rename semantics.
3. Serialized configuration cannot invoke arbitrary callables.
4. Missing-value behavior is explicit and tested.
5. Optional enrichments fail clearly when unavailable.
6. Stateful enrichment is bounded and reports its scope.
7. Record and batch implementations share fixtures.
