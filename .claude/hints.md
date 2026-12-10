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

## go

Bug classes: plan as `## architect`'s Bug classes paragraph says: each class whose
shape the change builds puts its `probe:` into the plan's tests. At verify, run
`python .claude/skills/tidy/mistake_scan.py <changed files>` (it scans the lines
changed since `HEAD`, untracked files whole) and check each lead against its class's
`safe:` list before declaring done. A lead ruled safe gets a trailing
`# mistake-ok: RMnnn` only when it would recur on every edit of that line; otherwise
drop it.
