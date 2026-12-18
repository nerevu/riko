# Project hints for the generic audit, architect and diagnose skills and the go command

## audit

Lead scripts for agents to verify: `.claude/skills/tidy/overlap_scan.py`
already covers test overlaps, misfits, and move candidates, and
`.claude/skills/tidy/wart_leads.py` covers API warts: unused keyword knobs,
Literal-keyed overload families, one-line delegates, unreferenced enum members
and record fields, and inert-docstring markers, whole tree in about 4 s: a few
hundred leads that need manual pruning because it misses values forwarded
through `partial`, `repeat`, and `**kwargs`; and
`.claude/skills/tidy/mistake_scan.py --since <ref>` or `--all --rule <code>` covers
the defect classes past fixes repaired.

For each finding, name the bug class whose `probe:` surfaced it (or "none"), so
`/triage` can tag its ref `; found by <class> probe`.

Typing: confirm an inferred type with `python .claude/skills/tidy/reveal_types.py
module:expr ...` instead of a hand-written `reveal_type` file.

## repo-arch-audit

Lead scans: `.claude/skills/tidy/wart_leads.py` lists the dead-knob, mode-flag,
duplicate-channel, and dead-code candidates (unused keyword knobs, Literal-keyed
overload families, one-line delegates, unreferenced enum members and record
fields, inert-docstring markers) for the whole tree in about 4 s: a few hundred
leads that need manual pruning because it misses values forwarded through
`partial`, `repeat`, and `**kwargs`.

Duplication: start from `python .claude/skills/tidy/reuse_scan.py --all` (code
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

Prove the fail with `.claude/skills/triage/fail_first.py`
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
`python .claude/skills/tidy/mistake_scan.py --classes`. For each class whose shape the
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

- `python .claude/skills/tidy/simplify_scan.py --all --shapes`: thin helpers to inline,
  paired lookups, and filtered comprehensions that share one skeleton
- `python .claude/skills/tidy/reuse_scan.py --all --tests --shapes`: code restating an
  existing riko, stdlib, or dependency helper, and near-identical constructions
- `python .claude/skills/tidy/precedent_scan.py --all`: unreleased names that invent
  vocabulary a stdlib, dependency, or riko precedent already names
- `python .claude/skills/tidy/wart_leads.py`: redundant channels, dead knobs, mode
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
  (`.claude/skills/tidy/complexity_scores.sh`)

Check ownership first: a phase that will rewrite the code owns its simplification. Each
accepted change must shrink the tree (net-negative lines, docs included) without a
behavior change. The sweep's findings go to the plan's decision checkpoints,
recommendation first, and the accepted ones become one work order of foundation
repairs. The plan summary states the expected net line change, and step 5's report
states the actual one.

## go

Bug classes: plan as `## architect`'s Bug classes paragraph says: each class whose
shape the change builds puts its `probe:` into the plan's tests. At verify, run
`python .claude/skills/tidy/mistake_scan.py <changed files>` (it scans the lines
changed since `HEAD`, untracked files whole) and check each lead against its class's
`safe:` list before declaring done. A lead ruled safe gets a trailing
`# intentional: <class>` only when it would recur on every edit of that line; otherwise
drop it.
