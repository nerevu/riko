# Project hints for the generic audit, architect and diagnose skills and the go command

## audit

Lead scripts for agents to verify: `.claude/tidy/overlap_scan.py`
already covers test overlaps, misfits, and move candidates, and
`.claude/tidy/wart_leads.py` covers API warts: unused keyword knobs,
Literal-keyed overload families, one-line delegates, unreferenced enum members
and record fields, and inert-docstring markers, whole tree in about 4 s: a few
hundred leads that need manual pruning because it misses values forwarded
through `partial`, `repeat`, and `**kwargs`; and
`.claude/tidy/mistake_scan.py --since <ref>` or `--all --rule <code>` covers
the defect classes past fixes repaired.

For each finding, name the bug class whose `probe:` surfaced it (or "none"), so
`/triage` can tag its ref `; found by <class> probe`.

Typing: confirm an inferred type with
`python ~/.claude/skills/tidy/scripts/reveal_types.py module:expr ...` instead of a
hand-written `reveal_type` file.

## repo-arch-audit

Lead scans: `.claude/tidy/wart_leads.py` lists the dead-knob, mode-flag,
duplicate-channel, and dead-code candidates (unused keyword knobs, Literal-keyed
overload families, one-line delegates, unreferenced enum members and record
fields, inert-docstring markers) for the whole tree in about 4 s: a few hundred
leads that need manual pruning because it misses values forwarded through
`partial`, `repeat`, and `**kwargs`.

Duplication: start from `python .claude/tidy/reuse_scan.py --all` (code
restating an existing helper's body, about 3 s) and hand each agent its
subsystem's leads.

Hotspots: rank candidate design hotspots by the top bug classes' recurring ref
notes (`mistake_scan.py --classes`).

## behavior-audit

Bug-class table: `mistake_scan.py --classes`.
For each finding, name the bug class whose `probe:` surfaced it (or "none"), so
`/triage` can tag its ref `; found by <class> probe`.

## repo-behavior-audit

Bug-class table: `mistake_scan.py --classes`.
For each finding, name the bug class whose `probe:` surfaced it (or "none"), so
`/triage` can tag its ref `; found by <class> probe`.

## diagnose

Prove the fail with `/triage`'s `fail_first.py`
(`--ref <commit before the fix> -- <test files> -k <selectors>`) instead of
stashing or checking out the old code; when that tree cannot import the tests, use
`--probe <script>` (a plain script importing only `riko`).

Bug-class table: `mistake_scan.py --classes`; record the fix's class there.

## architect

Ownership: check the plans/roadmap in `/triage`'s authority order.

Slicing: when the target is an unsliced planning phase (its TOML entry has no `slices`,
so the `planning-next` row names the phase itself), the planning step slices it first:
TOML slices, one lead-in each before its exit lead-ins, then `manage codegen
--planning`; nothing is built before that. Deferral and edge rules are in
`_docs/gameplans/implementation-sequence.md` § Slicing and deferral.

Bug classes: before writing work orders, run
`python .claude/tidy/mistake_scan.py --classes`. For each class whose shape the
design creates or changes (it opens, hands off, or closes streams or resources →
`close`; it adds or edits a sync/async twin → `parity`; it reads optional fields →
`truthiness`; and so on, judged from the class's probe and its `safe:` list), copy the
class's `probe:` into the acceptance checks of each work order that builds that shape,
and the plan's Risks section names those classes. Skip a class the design leaves alone;
a work order inherits a class only through what it builds.

Simplification sweep: every slice's step 1b also sweeps the whole repository for
simplifications, not just the files the slice touches. Tidy fixes the mechanical
per-diff leads (`simplify_scan` in its `--leads`), so this sweep is the detailed pass
that needs judgment. Open with the scanners, in one batch:

- `python .claude/tidy/simplify_scan.py --all --shapes`: thin helpers to inline,
  paired lookups, and filtered comprehensions that share one skeleton
- `python .claude/tidy/reuse_scan.py --all --tests --shapes`: code restating an
  existing riko, stdlib, or dependency helper, and near-identical constructions
- `python .claude/tidy/precedent_scan.py --all`: unreleased names that invent
  vocabulary a stdlib, dependency, or riko precedent already names
- `python .claude/tidy/wart_leads.py`: redundant channels, dead knobs, mode
  flags, repeated lookups
- `uv run --active --no-sync python -m riko.cli.manage lint --helpers`: single-use
  helper chains

Then look past the scanners with step 1b's lenses:

- two classes or paths that do one job (merge them)
- a wrapper or subclass that only forwards
- a mode, option, or parameter nothing varies
- hand-rolled code that a library or an existing shared helper replaces: read each
  shared helper module (`riko/base/_iterutils.py`, `_funcutils.py`, `_strutils.py`,
  ...) for bodies that restate `itertools`, `functools`, `operator`, `contextlib`,
  `anyio`, or a `meza` helper under another name
- a family of near-identical functions that one parameterized helper or a table
  collapses
- a shape copied three or more times (a shared helper, even a new one)
- a single-use multi-statement helper whose caller stays at C90 ≤ 9 once inlined
  (`~/.claude/skills/tidy/scripts/complexity_scores.sh`)

Check ownership first: a phase that will rewrite the code owns its simplification. Each
accepted change must shrink the tree (net-negative lines, docs included) without a
behavior change. The sweep's findings go to the plan's decision checkpoints,
recommendation first, and the accepted ones become one work order of foundation
repairs. The plan summary states the expected net line change, and step 5's report
states the actual one.

## go

Bug classes: plan as `## architect`'s Bug classes paragraph says: each class whose
shape the change builds puts its `probe:` into the plan's tests. At verify, run
`python .claude/tidy/mistake_scan.py <changed files>` (it scans the lines
changed since `HEAD`, untracked files whole) and check each lead against its class's
`safe:` list before declaring done. A lead ruled safe gets a trailing
`# intentional: <class>` only when it would recur on every edit of that line; otherwise
drop it.

## triage

Owner sources, in authority order (`owner_grep.py` ranks them in this order):
`--source _docs/gameplans/implementation-sequence.md --source '_docs/gameplans/*.md'
--source _docs/ROADMAP.md --source _docs/PHASE_CHECKLISTS.md --source
'_docs/gameplans/*.toml'`.

- `implementation-sequence.md` holds the forward order and each phase's goal (the
  first paragraph under its heading) and exit criteria (the
  `<phase>.add`/`.migrate`/`.delete` lead-ins). Exit criteria are binding: a
  `.delete` lead-in saying "no X may coexist" prohibits building X now, even as a fix.
- Topical gameplans: one semantic owner per concept, for the target semantics.
- `ROADMAP.md` routes when the owner isn't obvious; `PHASE_CHECKLISTS.md` says
  what's done vs. pending.
- Planning TOMLs (`_docs/gameplans/*.toml`) find an owning slice by id: its edges,
  dates (`designing`/`started`/`landed`), and riders; its prose lives under its
  `**<id>: <title>.**` lead-in in the same-named gameplan. A slice with `landed`
  set no longer owns anything.

Upstream-defect route: a meza/mezmorize defect riko works around belongs to
`_docs/gameplans/upstream-fixes.md`. The local workaround is the repair, and it
ships with an entry there plus a check in `riko/cli/_upstream.py` (run by
`manage upstream`) that calls the dependency directly.

Changelog rule: `docs/CHANGES.rst` is written against the last release. A local
repair gets a line only if the defect shipped in the last release and v0.67.0
already had it; a defect introduced since gets no bullet, and one that first
shipped after v0.67.0 is covered by the general **Fixes** bullet ("2026-introduced
defects share one bullet", `_docs/INTERNALS.md`). Run the trigger at both tags.

Merge point: the merge-base with `next` or `main`.

Repro environments: a CI leg reproduces in tox, `tox -e py312 -- pytest --no-cov
-q TARGET...` (bare) or `tox -e py313-extras -- ...` (all extras), for
`py312`/`py313`/`py314` with or without `-extras`.

`fail_first.py`: `--path riko`; a `--probe` script imports only `riko`.

Regression tests: add a row to the subject's existing table when one has the same
shape (`tests/__init__.py`).

Bug-class table: name the fix's class from
`python .claude/tidy/mistake_scan.py --classes`, add the fix's ref to that
class's `CLASS_HISTORY` refs (or add the class with a probe line), then run
`mistake_scan.py --rewrap` and `ruff format` on it. The count is derived from the
refs: each item before a `;` in a dated group counts, so a note goes after the `;`.
When an audit probe found the fix, the ref's note ends `; found by <class> probe`.
An uncommitted fix's ref reads `uncommitted (MM-DD <what>)`, and /wrapup fills it
once the user commits (subject ref while unmerged, hash once merged; never ask the
user). When the class has a `guard:` and the fix falls inside its slice, add the
fix's case as a row in that guard test; when the scanner has a rule for the class,
add the pre-fix line as a row in `.claude/tidy/test_mistake_scan.py` (also
for a `fixup!`). A `fixup!` gets no `CLASS_HISTORY` ref.

Tripwire placement and lint: follow the placements already used in
`tests/internal/`. Reasons never name a phase code or gameplan path
(`manage lint --terms` flags them); `manage lint --tests` fails a strict xfail
without `raises=`.

Issue/slice bookkeeping: a GitHub issue's number goes in the owning slice's
`issues` list in that gameplan's TOML (the gameplan note keeps the rationale and
the tripwire id, not "GitHub issue #N"); the tripwire's test id goes in the slice's
`flips` list, so `/land`'s `issue_leads.py` can suggest `(closes #N)`. When the
owning gameplan has no TOML yet, say so in the disposition.

Pre-merge review status: when the findings came from a pre-merge review of a phase
branch (the three external GPT audits: branch design, branch behavior, whole
repository; or `/deep-repo-audit`), end with which reviews are triaged on this
branch (this session plus the handoff's **Pre-merge reviews** line, each with its
date and audited sha) and the next step: name the GPT audits still to run or
triage; once all three are triaged, remind the user to run `/deep-repo-audit`;
once that is triaged too, the merge is next. Triage never launches a review. When
leftovers go to a fresh session, the pending `/sync-issues --create` line goes at
the end of `findings.md`.

## wrapup

Read by the user-level `/wrapup` (riko's copy moved to
`.claude/skills/disposed/wrapup-2026-12-23/` on 2026-12-23; its riko-only
`shot_progress.py` moved to riko's tidy scripts, now `.claude/tidy/`).

Owners:

- `_docs/IMPLEMENTED.md`: the as-built companion (what ships and where it lives; the
  "how it works" notes). Landing status lives in the planning TOMLs.
- `_docs/gameplans/*.toml` (planning data, authoritative status): set a slice's
  `designing`/`started`/`landed` date (or a decision's `settled`) in the owning TOML,
  add or edit the `**<id>: <title>.**` lead-in in the gameplan, then run
  `uv run --active --no-sync python -m riko.cli.manage codegen --planning` (the
  generator, before the gates). Never hand-edit a `<!-- planning-* -->` block.
- `_docs/PHASE_CHECKLISTS.md`: generated tables plus done-phase summaries; its `Suite:`
  line belongs to `/land`.
- The owning gameplan in `_docs/gameplans/`: slice prose and decisions.
- `docs/CHANGES.rst` (changelog; `docs/MIGRATION.rst` for renames). For a "before"
  claim, `python ~/.claude/skills/audit-changelog/scripts/release_probe.py VERSION
  PROBE.py --package 'riko[async]'`.
- `_docs/ROADMAP.md`: only when routing or ownership changed.
- The riko skill snapshot (`~/.claude/skills/riko/references/`): only when the session
  changed what it describes; edit the stale section in place, then set the "Snapshot
  basis" line to HEAD, date, and gate results (nothing else on that line). Skip it when
  the basis is at HEAD and accurate.
- Stable UPPERCASE `_docs/` files must not cite lowercase scratch docs (gameplans are
  exempt).

Handoff: the `session-handoff.md` memory. The Docket also draws on the
`<!-- planning-next -->` block in `_docs/gameplans/implementation-sequence.md`, in row
order from row 1. When docket item 1 is an unsliced phase, the Suggested command is
`/architect Slice <phase>`.

Landed gates: `test`, `check-types`, `verify-types`. Doc gates: `prettify`, `lint`,
`doctests` (prettify first: rumdl reflows the Markdown). When a landed gate failed at
setup, run only `uv run --active --no-sync python -m riko.cli.manage lint --docs`.

Extra evidence (beside the tidy launch):

- Scanner recall on this release's fixes:
  `bash .claude/tidy/replay_fixes.sh $(git log --format=%h $(git describe --tags
--abbrev=0)..HEAD --grep='^\[FIX\]')`.
  Each fix marked `unexplained` or `uncited` is a scanner miss: a candidate rule (check
  a drafted rule's leads with `mistake_scan.py --diff-ref HEAD riko tests benchmarks`)
  or a `;` note / probe line in `mistake_scan.py`'s `CLASS_HISTORY`.
- After `repoint_hashes.py`, run `python .claude/tidy/mistake_scan.py --remap`
  (fills each `uncommitted (MM-DD <what>)` ref with the fix's subject in angle brackets
  while unmerged, its hash once merged; place any ref it prints by hand), then
  `mistake_scan.py --unclassified` and cite each fix it lists in a class or
  `NON_BEHAVIORAL`. `CLASS_HISTORY` refs for a fix are fixups of that fix.
- `grep -n` in `~/.claude/skills/riko/references/` for the changed symbols and paths,
  plus the "Snapshot basis" line in `current-state.md`.
- On a phase branch (skip on `next`), the merge evidence:
  `mb=$(git merge-base next HEAD); echo "$(git branch --show-current): $(git rev-list
--count $mb..HEAD) commits since $(git log -1 --format=%ad --date=short $mb),$(git diff
--shortstat $mb HEAD)"; git log --first-parent --merges -5 --format='%h %ad %s'
--date=short next | while read h d s; do echo "$d $s: $(git rev-list --count $h^1..$h^2)
commits, from $(git log --reverse --format=%ad --date=short $h^1..$h^2 | head -1),$(git
diff --shortstat $h^1 $h)"; done`

Merge point: `git merge-base HEAD next` (base branch `next`).

Merge check (phase branches): weigh, with no threshold, whether the phase's planned work
has landed (slices `landed`, or `planning-next` moved past them), whether the next
docket items are post-merge work, and whether commits, days and diff size reach the
recent phase merges. When due, the review sequence becomes docket items, tracked in a
**Pre-merge reviews** preamble line (`pending` / `triaged <date> @ <sha>`):

1. The three external (ChatGPT) audits of the pushed HEAD: design and behavior audits
   of `next...<branch>`, and a whole-repository audit (push first when unpushed).
2. `/triage` of each audit's findings.
3. Once all three are triaged: `/deep-repo-audit`, then `/triage` of its blockers.
4. Rebase onto the latest `Merge branch … into next` commit and merge into `next` with
   `--no-ff`, branch named.

Name only the next undone step as a docket item (a GPT audit is the user's step, so the
Suggested command is then the next Claude step). Drop the line once merged.

Handover: docs that record a shipped commit (IMPLEMENTED, KEY_PATHS, RUNTIME_CONTRACT,
gameplan sentences about shipped behavior or moved paths, CHANGES lines) are fixups;
planning rulings, design records, new slices and a TOML with its regenerated blocks
form the one `[DEV]` commit.

Extra report: when a planning TOML or lead-in changed, remind the user to push, then
ask Claude to regenerate (`manage codegen --progress`), check the layout with
`python .claude/tidy/shot_progress.py` when it changed, and republish the
progress view. Feedback-memory drift candidates may also go to a `_docs/` standard or
`tests/__init__.py`.

## audit-tests

Read by the user-level `/audit-tests` (riko's copy moved to
`.claude/skills/disposed/audit-tests-2026-12-23/` on 2026-12-23).

Rule owners (cite them, don't restate them):

| Rule | Owner |
|---|---|
| tier, subject → file, class layout and order, tables, helpers, fixture scope, split/merge, search-before-adding | `tests/__init__.py` docstring |
| per-file subjects | `tests/<tier>/__init__.py` (generated by `manage codegen --tests`) |
| doctest vs pytest ownership | `_docs/DOCUMENTATION_STANDARD.md` (removing-examples rule 6 and "Doctests and unit tests share coverage") |
| layer jobs, pytest vs `manage lint` ownership, enforcement, protected tests | `_docs/gameplans/testing.md` §1, §3, §5 |
| pytest vs the other CI gates, riko contract vs Python/library behavior, the same-declaration rule | `_docs/gameplans/testing.md` §1; type-only cases go to `tests/typing/` |
| timeout as backstop only; bounds and their ladder | `tests/_timeouts.py` and `tests/__init__.py` docstrings |
| per-change checks | `/tidy` check 9 and `## tidy` below |

Commands: runner `uv run --active --no-sync`; test lint `python -m riko.cli.manage
lint --tests` (it enforces indexing, `Test<Subject>` classes, no top-level tests, no
private imports in `public/`, size advice, the longest-file ceiling, ladder bounds,
no marker equal to the backstop, `subprocess` timeouts, awaiting async tests, no
tracked-doc reads, and inline-table ceilings: don't re-report those); type gate
`--check-types`; coverage package `riko`, with
`~/.claude/skills/audit-tests/scripts/covdiff.coveragerc`.

Scanners: `.claude/tidy/overlap_scan.py [--files F ...] --limit 0 --json`
(shapes, `doctest-args`, `doctest-raises`), `move_tests.py`
(`--delete/--drop-row/--merge/--place/--place-leads`), `fit_bounds.py FILE...` over
three `--durations=0` runs, and `mistake_scan.py --classes` to rank file groups (the
top classes' modules get the smaller groups).

Timeouts: every bound is the smallest ladder step at least five times the worst of
the three runs; an inner bound is capped below its enclosing block or marker.

Protected: the compile, concurrency, streaming, and core lifecycle classes
`testing.md` §5 names, and sync/async mirrors.

Extra false positives: the generated-file drift guards in `test_codegen.py` and
`SCRIPTS` in `test_cli.py` are not tests that should be lints; `Pipeline.with_resource`
vs `Context.with_resource` and `.map(**kw)` are distinct entry points; a factory the
async half of a twin uses is not a single-user helper; RUF029, ARG, and PLR2004 hits on
tests are mostly fakes and fixture data.

Slice-plan gates: a bare `codegen --tests`, then `lint --all`, `test --ratchet`, and
`--check-types`, each through `gates.py run` with `/land`'s command. Fixture probes run
in a `handover.py --probe HEAD --ledger <scratchpad>/plan-out` worktree. Script
candidates go to `.claude/skills/drafts/`; dropped or folded ones to
`.claude/skills/disposed/` (never deleted by agents).

## audit-changelog

Read by the user-level `/audit-changelog` (riko's copy moved to
`.claude/skills/disposed/audit-changelog-2026-12-23/` on 2026-12-23).

Changelog: `docs/CHANGES.rst`. Sections New, Changes, Removed, Fixes, Dev, in the
order `_docs/INTERNALS.md` gives; the unreleased top-level groups are fixed, so
`NEW GROUP` is a finding (a new line is a sub-bullet of an existing group).

Rule owners (cite them, don't restate them):

| Rule | Owner |
|---|---|
| user-observable only, 2026-defect summary bullet, summary-first shapes, one entry per unreleased feature, section and subject order, no type entries, define once, released sections keep shipped names, citation form, renames as lookup, no cross-section pointers | `_docs/INTERNALS.md` (the changelog bullets after "Changelog style") |
| per-release renames never in MIGRATION; whole-API redesign map is the one exception | `docs/MIGRATION.rst` (its own scope sentence) |
| supported public names | `riko/base/_api_surface.py` |
| banned terms in shipped text | `BANNED_TERMS` in `riko/cli/_lint_terms.py` (`manage lint --terms`) |

**Not findings.** The user has declined these before; don't raise them:

- a renamed parameter callers pass positionally (any position) missing from the rename
  list; a defaulted or keyword parameter rename does belong there;
- a dependency floor, cap, or lock change with no line (only a riko behavior change a
  dependency causes gets a line, worded as behavior);
- a type alias, `TypedDict`, `Protocol`, other `riko.types` name, or constant with no
  line anywhere (types get no entry at all, per "No type entries" in
  `_docs/INTERNALS.md`; a bullet that *does* cite one is a TRIM finding), and no
  released reference point backfilled for one;
- a name outside the supported surface with no line (it gets none; it is a finding only
  when a bullet *does* cite it);
- a placeholder that raises `NotImplementedError` with no line;
- a rename or removal of a pre-v0.28 name, or a parameter whose function is named,
  lacking a released reference point.

Fix-origin rule: a Fixes bullet's defect must predate the 2026 rewrite. Read the
v0.67.0 code (`git show v0.67.0:path`); to run it, probe v0.66.0. A 2026-origin fix
belongs in the "Defects that earlier 2026 releases introduced" summary (extend its
class list when the class is missing); a defect introduced and fixed this cycle gets
nothing. Report a misplaced one as NOT SHIPPED with that summary as the edit.
Surface coverage (check 5) includes `*Conf` keys and `RIKO_*` variables.

Packages: `surface_diff.py --package riko --package riko.ext --package riko.types
--package riko.bado --package riko.modules --package riko.io`; `changelog_refs.py`
takes the same six `--package` options plus `--path riko --accept pprint2 --accept
topsort --accept multi --accept subtypes`, and for `--cited` also `--surface
riko.base._api_surface --surface-attr STABLE --surface-attr EXTENSION
--surface-attr TYPES`. Its `pre-first-tag` exemption is the pre-v0.28 ruling
(2026-11-10). The first run after the move rebuilt `.git/changelog-refs-qw.json`'s
keys (about 11 s).

Runner: `uv run --active --no-sync`, as in `.claude/land/land.toml`. `--active` follows
the shell's `VIRTUAL_ENV`: when that is another project's venv (a shell inherited from
another repo), `--cited` fails with `No module named 'pygogo'`; drop `--active` there
(`.venv` links to riko's venv).

Widows: the audit and the shared tidy leads run the shared `changelog_widows.py`,
which defaults to `docs/CHANGES.rst` here.

Probe recipe: `release_probe.py "${TAG#v}" PROBE.py --root "$SCRATCH" --package
'riko[async]'`; for a pre-2026 release add `--python cpython-3.8-macos-x86_64
--build-pin 'setuptools<58' --build-pin 'cython<3'` (the x86_64
interpreter: see `## tidy`; `/tidy` now uses this shared copy). Every probe
prints `riko.__file__` first.

Coverage drafts: `.claude/skills/drafts/signature_diff.py` (parameter changes of the
tag's stable functions) and `.claude/skills/drafts/surface_signature_diff.py`
(import-based signatures; pass it the extracted tree, `"$SCRATCH/rel"`) extend
`surface_diff.py`. They are unapproved drafts: invoke each as its header says, and
verify each lead. Probe kit: `.claude/skills/drafts/changelog-probes/` holds the
2026-11-18 probes, one folder per section group; reuse and adapt one before writing a
new one.

Agents: split a whole-section accuracy audit by section group, e.g. New; Changes to
"Renamed"; the rest of Changes; Removed + Fixes.

Doc homes (check 9): the Cookbook, FAQ, DAG_FORMAT, or the docstring.

Traps:

- the 2026-11-01 audit checked only before-states, and the 2026-11-18 probes found
  claims wrong at HEAD;
- a summary written from memory had 7 of 11 items wrong (2026-11-18);
- running HEAD's riko when the tag's was meant: check `riko.__file__`.

## tidy

Read by the user-level `/tidy` (riko's copy moved to
`.claude/skills/disposed/tidy-2026-12-23/` on 2026-12-23; its riko-only scanners live
in `.claude/tidy/`). Runner `uv run --active --no-sync` (drop `--active` when
`VIRTUAL_ENV` is another project's venv); `<manage>` is
`uv run --active --no-sync python -m riko.cli.manage`.

Rule sources, in order (one batch):

- `CLAUDE.md`: cross-cutting invariants, coding style, the verb table,
  `StrEnum`/`Literal`, the coroutine prefix, `pipeline`/`flow`, workflow type names.
- `_docs/DOCUMENTATION_STANDARD.md`: the Reserved terms table, no internal jargon,
  doctest and docstring rules.
- `_docs/gameplans/implementation-sequence.md` and the topical gameplan for the
  touched area, with their planning TOMLs (`_docs/gameplans/*.toml`: slice dates,
  edges, decisions), to tell an owned gap from a defect (owner sources and their order:
  `## triage`).

Not findings: identifiers the Reserved terms rows keep (callable-sense "pipe", the
`*_key` conf names, `ModuleStore`), wording a pending phase replaces (the `Sinks`
category, send/receive "target"), and gameplans keeping older wording until touched.

Scope and leads: the `tidy` gate's `leads` is `.claude/tidy/leads.py`, so the scope
call is `python ~/.claude/skills/land/gates.py scope tidy --leads`. It prints riko's
own leads: `lint`, `mistake_scan`, `reuse_scan`, `reuse_shapes`, `precedent_scan`,
`simplify_scan`, and `overlap_scan --files` (each touched `tests/<tier>/test_*.py`).
They don't include the shared ones, so chain the shared `leads.py` as the tidy skill
says, with hint options `--roots riko tests docs _docs examples README.rst
CONTRIBUTING.rst` (its changelog default finds `docs/CHANGES.rst`). Its `lint` section
ran `<manage> lint --terms --literals --docstrings --bindings --tests --helpers`, which
owns banned phrases and phase codes in shipped text, summary verbs and bare variadic
entries, `pipeline`/`flow` bindings, test file and class layout, and single-use helper
chains. Shared-script options here:
`section_refs.py FILE OLD NEW --root _docs --root .claude --root docs --root
':(exclude)_docs/archive'`; `example_scan.py dups riko examples`; `lift_constants.py
--generated _configs.py --generated _names.py --generated _module_ids.py`.

Reading riko's leads (leads, not findings; sort each into §4's buckets):

- `mistake_scan`: the defect classes past fixes kept repairing, most-often-fixed
  first, plus a second `return`. Verify each against check 4 and the rule's message
  (truthiness is a finding only when a falsy value is realistic; a `0` the docstring
  names as a sentinel is not). A lead ruled safe gets a trailing `# intentional:
  <class>` only when it would recur on every edit of that line. `mistake_scan.py
  --classes` prints each class's rules, probe and safe shapes.
- `reuse_scan`: code restating an existing helper's body, both directions; test
  helpers (`tests/_*.py`) index for test sites only, and the stdlib and dependency
  functions riko leans on (`reuse_library.py`: meza, AnyIO, attrs, dateutil, ...) are
  `idiom` tier. Adopt an `exact` lead mechanically; adopt an `idiom` lead only when the
  site gets shorter and the types stay narrow, else mark `# reuse-ok: helper` or hand it
  back. `private: promote?` is a private helper wanted elsewhere; `duplicate helper` a
  second definition of one body.
- `reuse_shapes` (`reuse_scan.py --shapes`): clusters of near-identical dict, call and
  literal constructions a changed line joins; align the values and share one constant or
  builder, or mark `# reuse-ok`. `--all --tests --shapes --spans SPEC` sweeps
  (`examples,tests`; `riko,mixed`).
- `precedent_scan`: unreleased names that invent vocabulary a precedent names (`noun`,
  `delegate`, `alias`, `ruled`): rename to the precedent or hand it back; a new ruling
  adds a `PRECEDENTS` row.
- `simplify_scan`: `inline` (a one-statement private helper used once, or a private
  subclass forwarding `__init__`) and `lookup` (rewrite as `gen_mismatches(get, keys,
  first, second)`, `riko/base/_iterutils.py`); mechanical unless a ruling keeps it
  (record it in the script's `KEPT`, never as a comment). The whole-tree sweep belongs
  to the architect pass (`## architect`).
- `overlap_scan`: test overlaps, misfits, move candidates, rows a few columns too long,
  `twins`, `endless`, `once`, `determinism`, `drains`, `placement`. Read its full output
  once; never pipe it through `head`/`grep` and rerun (`--limit` caps it). Rerun
  `.claude/tidy/overlap_scan.py --files <file>...` only for a file the change touched
  indirectly; `--where NAME` finds a test's home.

Vocabulary (check 1): the Reserved terms table, the supported names in
`riko/base/_api_surface.py`, and `BANNED_TERMS` (`riko/cli/_lint_terms.py`); the hand
check is for a new name that reuses a reserved term in another sense. Naming (check 2):
the verb table (a `get` that loads, a non-idempotent `normalize`, a precondition not
named `require_*`); `a`/`_a` prefix only with a sync twin.

Structure (check 3, riko rules only): a helper duplicating a shared one (`partition`,
`map_values`, `maybe_aclosing`, `ROOT_DIR`/`PACKAGE_DIR`). House record shapes: a field
whose only constructor computes it from other data (store the input, derive a
`cached_property`); a private init alias or `Factory` carrying a derived value; a free
function over one record called only by its owner (a method or property); a free
function building `X` (an `X.from_*` classmethod); a closure factory branching on a
union its callers already know; an attrs class whose only behavior is a forwarding
`__call__` (`functools.partial`); the same filter or narrowing in two or more places
(one cached view on the owning type); a check comparing a view against its own source;
the same validation in a classmethod and the constructor; `Callable[..., X]` for a fixed
signature (a callback `Protocol`); a role type spelled out three or more times (a `type`
alias); a bool property restating `x.attr is None`. The inline limit is C90 ≤ 9
(`complexity_scores.sh`); also keep per-item-closing generators.

Loose ends (check 5): phase codes in xfail reasons, test names, docstrings, comments,
or runtime messages; a strict xfail whose owning phase has landed.

Changelog (check 6): `docs/CHANGES.rst`, written against the last release. A fix for a
2026-introduced defect needs no bullet (the general Fixes bullet covers it, per
`_docs/INTERNALS.md`; `## triage` has the full rule); per-release renames never go in
`docs/MIGRATION.rst`. Release probes: `release_probe.py VERSION PROBE.py --root
"$SCRATCH" --package 'riko[async]'`; pre-2026 releases add `--python
cpython-3.8-macos-x86_64 --build-pin 'setuptools<58' --build-pin 'cython<3'` (the
x86_64 interpreter runs under Rosetta and takes `cffi`'s Intel wheel, which has no
Python 3.8 arm64 build to compile under the `setuptools<58` pin).

Doc owners (check 7): `_docs/KEY_PATHS.md` and `_docs/INTERNALS.md`, plus gameplans and
`CLAUDE.md`. Doc hygiene (check 8): `_docs/` paths in shipped text. When the scope
touches `_docs/research/inspiration/`, run `python .claude/tidy/inspiration_drift.py`:
a snapshot whose body differs from its `source:` readme is a finding, and snapshot
bodies are never edited. `.claude/tidy/sync_snapshot.py` installs candidates and copies
staged snapshots back; `.claude/tidy/removed_content.py` lists dropped-content leads
after a readme rewrite; the shared `readme_flag_check.py README REPO` lists flags a
rewritten readme cites that its source repo never defines.

Tests (check 9): tiers per `tests/__init__.py` (functional if it runs a CLI command,
`examples` pipeline, or stored fixture end to end; public if it uses only supported
names; else internal), `manage lint --tests` for the index row and class layout, and
`_docs/gameplans/testing.md` §1 for what is not pytest's (`--check-types`, collection,
a tox leg, a Python or library contract such as `FrozenInstanceError`). Tables are a
module-level constant of one-line `pytest.param` rows with ids. If `manage test
--ratchet` reports more uncovered lines, find the lines the change stopped executing
first. When the change splits or merges a test file, check every test in the touched
files. Make moves with `python .claude/tidy/move_tests.py` (`DEST SPEC... [--before
CLASS] [--rename NEW] [--with-helpers] [--dry-run]`; `--check`, `--merge DEST_CLASS
SPEC...`, `--sort`, `--delete`, `--drop-row path::TABLE ID...`, `--place path::NAME...
--above NAME`, `--place-leads FILE...`, `--plan-split FILE`, `--plan-concept REGEX
FILE`; moves repoint doc citations).

Act (§4): a fix that edits `examples/` is proved behavior-neutral with
`python .claude/tidy/snapshot_examples.py OUT` before and `--compare OUT` after (exit 1
and the first differing section on any change; about 6 s). A regex-able finding class
that recurs goes to `BANNED_TERMS` (with its Reserved terms ruling) or a new `manage
lint` check.

Verify (§5): `<manage> prettify && <manage> lint --terms --literals --docstrings --docs
--bindings && uv run --active --no-sync python -m pytest --no-cov -q <test modules for
the touched files>`. After editing a script in `.claude/tidy/`, run its smoke tests:
`uv run --active --no-sync pytest .claude/tidy/ --no-cov`.

Script candidates and drafts: `.claude/skills/drafts/`; dropped or folded ones move to
`.claude/skills/disposed/`.

Other riko-only scripts in `.claude/tidy/` (see the sections that use them):
`wart_leads.py` (`## audit`), `reuse_ab.py` (A/B timing of reuse-scan changes),
`fit_bounds.py` (`## audit-tests`), `replay_fixes.sh` and `shot_progress.py`
(`## wrapup`). The full pre-conversion skill text is in
`.claude/skills/disposed/tidy-2026-12-23/SKILL.md` (git-ignored, local only).

Test ownership details (check 9) that the shared skill states only in brief: an edge
or error case in both a doctest and pytest leaves the doctest when the doctest already
shows several other basic use cases; when it does not, rewrite the doctest to show
basic usage and keep the edge case in pytest. Basic usage lives in its most appropriate
doctest (move it there, following the move down to the doctest it leaves), never
duplicated just to give a doctest something to run. A doctest grown past basic usage
moves its extra cases into its subject's test table; a fold that grows the file needs
its rows compacted (shorten the id or `match`, or alias a repeated value; never a bare
`param` import). After a split or merge, helpers whose users changed move beside their
class (one user) or to `tests/_*.py` (several).
