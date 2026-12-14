# Upstream fixes gameplan

This file is the one owner for defects and gaps in riko's dependencies that riko works
around locally. Each entry names the dependency defect, the riko workaround, the check
that detects the dependency fix, and what riko deletes once that fix ships.
Semantics that a feature gameplan owns (conversion helpers in `database-transforms.md`,
cache behavior in `cache.md`, CSV writing in `artifact-conversion.md`) stay there; this
file only tracks the dependency side.

## How tracking works

- **Checks call the dependency directly.** Every defect riko works around has a check
  in `riko/cli/_upstream.py` that calls the dependency, never riko, and checks for the
  behavior riko needs. A check through riko would pass already, because the workaround
  hides the defect. `manage upstream` runs every check and prints its state: `present`
  while the defect remains, `fixed` once a dependency release fixes it, `error` when
  the check itself breaks, and `skipped` when the dependency is not installed. It
  exits nonzero on any `fixed` or `error` check.
- **A new locked version is the trigger, and the sync is automatic.** After a
  successful upgrade, `manage upgrade` warns on each `fixed` or `error` check without
  failing. Whenever `uv.lock` moves a dependency that has an entry here, `/land`'s sync
  step runs `manage upstream`. A `fixed` check means: raise that dependency's floor to
  the locked release, then delete the workaround, its check, and its entry here. riko
  resolves meza from PyPI releases only (`INTERNALS.md`, meza bullet). Nobody edits
  this file by hand.
- **A defect with no workaround** (riko lives with it) keeps its check or tripwire
  where the owning gameplan put it and gets an entry here that points at it.
- **Upstream work** happens in the dependency's own repository, and each defect's
  issue line links its upstream report. Each entry's branch/PR line is refreshed in
  the same `/land` step from the meza checkout's branches and open pull requests, so a
  fix that is written but not yet released is not lost.
- **A new workaround adds an entry and a check in the same change.** `/triage` routes
  dependency defects here.

## meza

Local checkout: `~/Documents/Projects/meza`. Releases go to PyPI; riko's floor is
`meza>=0.48.1`.

### 1. `read_csv` raises on an empty source

- **Defect:** `meza.io.read_csv` on an empty source raises
  `RuntimeError: generator raised StopIteration`; its `reader` calls `next(f)` on the
  empty file (`meza/io.py`, `reader`).
- **Workaround:** `gen_rows` (`riko/io/_sync.py`) drops that error before the first row;
  the `csv` and `fetchtable` readers both wrap their meza rows in it.
- **Check:** `manage upstream` check
  `read_csv_yields_nothing_for_an_empty_source`.
- **Delete on fix:** `gen_rows` and its four call sites; keep
  `tests/internal/test_modules.py::TestCsvParser::test_empty_csv_yields_no_rows`.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/72>

### 2. `Reencoder` decoding, `read(n)`, and close

- **Defects:** with `remove_BOM=True`, latin-1 raises `UnicodeEncodeError` and UTF-16
  raises `UnicodeError` (meza strips the BOM as a byte set from encoded bytes); a
  UTF-16-LE source loses every line after the first; `read(n)` ignores `n`; `close()`
  leaves the source open.
- **Workaround:** `Reencoder` (`riko/io/_reencode.py`) replaces meza's constructor,
  `read`, and `close` wholesale, with `gen_without_bom` (`riko/io/_reencode.py`)
  stripping the BOM from decoded text.
- **Checks:** `manage upstream` checks
  `reencoder_decodes_with_bom_removal[bom-latin-1]`,
  `reencoder_decodes_with_bom_removal[bom-utf-16]`,
  `reencoder_decodes_with_bom_removal[utf-16-le]`, and
  `reencoder_decodes_with_bom_removal[read-n]` (one per decoding defect), and
  `reencoder_close_closes_its_source`.
- **Delete on fix:** the overridden methods, once every row passes; the subclass may
  stay for riko's `owner=` close hook.
- **Upstream branch/PR:** none yet. The port is riko's `_decode`/`_gen_lines` logic.
- **Upstream issue:** <https://github.com/reubano/meza/issues/73>

### 3. `Objectify` has no length

- **Defect:** `len(meza.fntools.Objectify(...))` raises `TypeError`.
- **Workaround:** `Objectify.__len__` (`riko/coercion/_objectify.py`).
- **Check:** `manage upstream` check
  `objectify_has_a_length`.
- **Delete on fix:** the `__len__` override.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/74>

### 4. `IterStringIO` lacks the buffer protocol

- **Defect:** `bytes()`/`memoryview()` on `meza.io.IterStringIO` raise `TypeError`.
- **Workaround:** `IterStringIO.__buffer__` (`riko/io/_reencode.py`).
- **Check:** `manage upstream` check
  `iterstringio_supports_the_buffer_protocol`.
- **Delete on fix:** the `IterStringIO` subclass.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/75>

### 5. meza ships no type information

- **Defect:** meza has no `py.typed` and no annotations.
- **Workaround:** hand-written stubs in `typings/meza/` (13 of their `pyright: ignore`
  comments cover meza's own method-override clashes), the `TYPE_CHECKING` stand-in for
  `Objectify` in `riko/coercion/_objectify.py`, the typed `chunk` pass-through
  (`riko/io/_async.py`), and the meza row casts in `csv.py`/`fetchtable.py` (whose
  removal R10 owns, `implementation-sequence.md`).
- **Check:** `manage upstream` check
  `meza_ships_type_information`.
- **Delete on fix:** `typings/meza/` and the `Objectify` stand-in, after checking that
  meza's annotations satisfy riko's pyright and `--verifytypes` gates.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/76>

### 6. Helpers riko keeps that belong in meza

- **Gap:** `listize` (`riko/coercion/_sequences.py`), `cast_datetime`
  (`riko/coercion/cast.py`), and `group_by` (`riko/modules/_sortutils.py`) are general
  conversion helpers. Their target semantics are owned by `database-transforms.md` §25.
- **Check:** none; these are features meza lacks, not defects.
- **Delete on fix:** each riko copy once meza ships its equivalent.
- **Upstream branch/PR:** none yet.

### 7. `records2json` writes sets in hash order

- **Defect:** `meza.convert.records2json` writes a set cell in iteration order, so the
  same items serialize differently from run to run (`PYTHONHASHSEED`-dependent for
  strings).
- **Workaround:** `records2json` and `_SortedSetEncoder` (`riko/io/_serialization.py`)
  replace meza's converter for the `json`/`jsonl` formats and write sets sorted.
- **Other differences:** riko's `records2json` also differs from meza's in three ways,
  each verified against meza's converter (2026-12-14):
  - with `newline=True`, it ends every line with `\n`; meza omits the last one, so
    appended JSON lines run together;
  - it accepts an iterator of records; meza raises
    `TypeError: Object of type list_iterator is not JSON serializable`;
  - it raises `ValueError` for `newline=True` with an `indent`; meza writes each record
    over several lines.
- **Check:** `manage upstream` check
  `records2json_writes_sets_sorted`.
- **Delete on fix:** riko's `records2json` and `_SortedSetEncoder`, once meza writes
  sets sorted and matches the three differences above (or riko keeps a thin wrapper for
  the ones meza declines); register meza's converter in `CONVERSION_FUNCS` again (check
  its other options still match riko's sorted keys and non-ASCII output).
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/77>

### 8. `chunk` splits a `str`/`bytes` into lists

- **Defect:** `meza.fntools.chunk` yields lists of characters for a `str` and lists of
  ints for `bytes`, while a file-like source yields `str`/`bytes` chunks. Fixing it
  changes meza's return shape for existing callers, so it needs a meza major-version
  decision.
- **Workaround:** `_chunk_content` (`riko/io/_async.py`) joins each list back into a
  `str` or `bytes`.
- **Check:** `manage upstream` check
  `chunk_splits_a_str_into_strs`.
- **Delete on fix:** the join branches in `_chunk_content`.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** <https://github.com/reubano/meza/issues/78>

### 9. `write` miscounts the bytes it wrote

- **Defect:** `meza.io.write` adds `chunksize or len(text)` per chunk, so it counts
  characters rather than bytes and a full chunk for a short last one.
- **Workaround:** `_write_destination` (`riko/runtime/_export.py`) returns a path's size
  change, or a file's position change, instead of meza's count.
- **Check:** `manage upstream` check
  `write_returns_the_bytes_written`.
- **Delete on fix:** the size and position bookkeeping in `_write_destination`; keep the
  newline it adds before appending.
- **Upstream branch/PR:** none yet.

### 10. `write` and `records2csv` repeat a byte order mark

- **Defect:** `meza.io.write` encodes each chunk on its own, so an encoding with a byte
  order mark (`utf-16`, `utf-8-sig`) writes one per chunk. `records2csv(bom=True)` adds
  a mark character even when the encoding writes its own, so the file starts with two.
- **Workaround:** in a binary `mode`, `_write_destination` (`riko/runtime/_export.py`)
  encodes a path's content once before meza chunks it. A text `mode` passes the text
  through, so the file handle's own encoder writes one mark (see entry 11 for why bytes
  cannot go to a text handle). `export` drops `bom` when the encoding writes its own
  mark.
- **Checks:** `manage upstream` checks
  `chunked_write_has_one_byte_order_mark` and
  `records2csv_leaves_the_mark_to_an_encoding_that_writes_one`.
- **Delete on fix:** the binary-mode one-time encoding in `_write_destination` (keep
  the mark it leaves off an append) and the encoding's `bom` drop in `export` (keep the
  drop on an append to a non-empty file).
- **Upstream branch/PR:** none yet.

### 11. `write` splits a multibyte character written to a text-mode file

- **Defect:** given bytes content and a text `mode`, `meza.io.write` decodes each chunk
  on its own, so a chunk that ends inside a multibyte character fails, and its error
  handling surfaces an unrelated `UnsupportedOperation`.
- **Workaround:** `_write_destination` (`riko/runtime/_export.py`) encodes a path's
  content to bytes only in a binary `mode`; a text `mode` gets text.
- **Check:** `manage upstream` check
  `chunked_bytes_write_to_a_text_file_keeps_multibyte_characters`.
- **Delete on fix:** nothing; passing text to a text-mode handle stays correct.
- **Upstream branch/PR:** none yet.

### 12. `detect_encoding` reports no byte order

- **Gap:** `meza.io.detect_encoding` passes chardet's result through, which names a
  marked file `UTF-16` or `UTF-32` without its byte order, and guesses an unmarked
  short file (`x\x00\n\x00` reads as `ascii`). Reading needs no more, since those
  decoders read the mark themselves, but continuing a file needs the order: riko reads
  the mark itself in `resolve_append_encoding` (`riko/io/_sync.py`). An enhancement
  would check the first bytes against the `codecs.BOM_*` marks before chardet runs and
  report the order-explicit codec (`utf-16-be`), and stop reading once a mark settles
  it. riko could then resolve an append's encoding through meza, and would gain a
  detector for reads that arrive without an `encoding`; riko calls `detect_encoding`
  nowhere today, and chardet would become a direct dependency.
- **Check:** none; this is a feature meza lacks, not a defect.
- **Delete on fix:** `resolve_append_encoding`'s mark table, once meza reports the
  order and the `meza>=` floor reaches that release.
- **Upstream branch/PR:** none yet.

## mezmorize

Cache behavior that belongs in mezmorize is owned by `cache.md`; no current riko
workaround.

## anyio

The async backend (`riko.bado`); the version is locked in `uv.lock`.

### 1. `chain` leaves the iterable it is reading open when closed

- **Defect:** `anyio.itertools.chain(...)` closes only its outer iterable on `aclose`,
  an early exit, or a failure; the inner iterable it is reading stays open until garbage
  collection (`anyio/itertools.py`, `Chain.from_iterable`).
- **Workaround:** riko's own `async_chain` and `async_chain.from_iterable`
  (`riko/bado/_aiterutils.py`) close the iterable being read and the outer iterable on
  exit, instead of re-exporting anyio's `chain`.
- **Check:** `manage upstream` check
  `chain_aclose_closes_the_iterable_it_is_reading`.
- **Delete on fix:** `async_chain`'s body; re-export anyio's `chain` from
  `riko/bado/_backend.py` again; keep
  `tests/internal/test_stream_helpers.py::TestAsyncMap::test_closing_a_chain_closes_the_iterable_it_is_reading`.
  `async_flatten` (`riko/bado/_aiterutils.py`), which delegates to
  `async_chain.from_iterable`, follows it onto AnyIO's `chain.from_iterable`.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** none filed yet.

## basedpyright

The type gate (`manage lint --check-types`); the version is locked in `uv.lock`.

### 1. `reportExplicitAny` misses a qualified `Any`

- **Defect:** as of basedpyright 1.40.2, `reportExplicitAny` reports a bare `Any`,
  aliased or not, but not one reached through a module attribute: `typing.Any`, `t.Any`
  after `import typing as t`, or `typing_extensions.Any`, including nested
  (`list[typing.Any]`), quoted, and return annotations.
- **Workaround:** `manage lint --qualified-any` (`_lint_qualified_any` in
  `riko/cli/_lint.py`, part of `--all`) fails on each such `Any` under `riko/`.
- **Check:** `manage upstream` check `reportexplicitany_reports_a_qualified_any`,
  which runs basedpyright on a module holding `import typing` and `x: typing.Any`
  (plus a bare `Any` as a control).
- **Delete on fix:** once basedpyright reports a qualified `Any`, delete the
  `--qualified-any` selector, its function, its tests, and this entry.
- **Upstream branch/PR:** none yet.
- **Upstream issue:** none filed yet.
