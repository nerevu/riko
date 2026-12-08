# Project hints for the generic audit, architect and diagnose skills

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

## behavior-audit

Bug-class table: `mistake_scan.py --classes`.

## repo-behavior-audit

Bug-class table: `mistake_scan.py --classes`.

## diagnose

Prove the fail with `.claude/skills/triage/fail_first.py`
(`--ref <commit before the fix> -- <test files> -k <selectors>`) instead of
stashing or checking out the old code.

Bug-class table: `mistake_scan.py --classes`; record the fix's class there.

## architect

Ownership: check the plans/roadmap in `/triage`'s authority order.

Slicing: when the target is an unsliced planning phase (its TOML entry has no `slices`,
so the `planning-next` row names the phase itself), the planning step slices it first:
TOML slices, one lead-in each before its exit lead-ins, then `manage codegen
--planning`; nothing is built before that. Deferral and edge rules are in
`_docs/gameplans/implementation-sequence.md` § Slicing and deferral.
