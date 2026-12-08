---
name: audit-changelog
description: Audit the unreleased section of riko's docs/CHANGES.rst against the last release tag — before-states that never shipped, after-states that don't hold at HEAD, fixes for 2026-introduced defects that need no bullet, bullets in the wrong section or outside the fixed groups, renamed or removed names with no released reference point, surface changes with no bullet, summary items that break their summary's contrast, and size/shape (word counts, long lines, details that belong in a doc home). Scoped to the whole unreleased section, one section, or the uncommitted changelog edits. Read-only: verified findings with tag-vs-HEAD evidence, then a triage handoff. Use when the user says "audit the changelog", "verify the changelog bullets", "check the new changelog entries", "is the changelog accurate?", "what can be trimmed from the changelog?", or "does every bullet hold against the release?". The per-change check while landing is /tidy §3.6; a branch's changelog gaps inside a regression review are /behavior-audit.
---

# Audit the changelog (find and verify, don't fix)

The audit request is: $ARGUMENTS

The deliverable is a findings report. Do not modify `docs/CHANGES.rst`, any doc, the
git index, or the repo tree. Fixes happen afterwards through /triage. Probes,
extractions, and venvs live in the session scratchpad (`SCRATCH`), run with their cwd
there, and are never deleted.

The rules have owners. Cite them in findings; don't restate them in the report:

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

## 1. Resolve the scope and dimensions

- **Uncommitted edits** ("the new entries", "my unstaged edits"):
  `git diff HEAD -- docs/CHANGES.rst` (staged and unstaged together). Lead only, no
  agents.
- **One section or group**: that part of the unreleased section.
- **Whole unreleased section** (no args, "the changelog"): every bullet.

Then the dimensions. The request usually names a subset; run only those:

- **A. accuracy**: before-states at the tag, after-states at HEAD, summary contrasts
  (§3 checks 1–4 and 8);
- **B. coverage**: surface changes with no bullet, reference points (§3 checks 5–6);
- **C. fit**: section and group fit (§3 check 7);
- **D. size**: words, shape, and doc homes (§3 check 9).

No dimension named means all four. State the scope, the dimensions, the release tag
(`git describe --tags --abbrev=0`), and the baseline from §2.

## 2. Script the baseline first

Run in one Bash call from the repo root:

```bash
TAG=$(git describe --tags --abbrev=0)
python .claude/skills/audit-changelog/changelog_stats.py --rev HEAD --groups
python .claude/skills/tidy/changelog_widows.py
python .claude/skills/wrapup/surface_diff.py --ref "$TAG"
python .claude/skills/audit-changelog/changelog_refs.py
uv run --active --no-sync python .claude/skills/audit-changelog/changelog_refs.py --cited
mkdir -p "$SCRATCH/rel" && git archive "$TAG" | tar -x -C "$SCRATCH/rel"
```

`changelog_stats.py` prints words, groups, sub-bullets, and lines over 88 columns per
section. With `--rev HEAD` it also prints each section's word delta and a `NEW GROUP`
line (exit 1) for any top-level group the committed copy lacks (compare only against a
revision whose first section is the same unreleased release, never the tag).
`changelog_widows.py` lists bullets of any length that a rewording cutting `over=`
characters would fit on one line fewer: a cue to reword, never to re-wrap.
`changelog_refs.py` lists each old name a Renamed or Removed item cites that no released
section names, with the first tag whose code has it and `newest=absent` when the newest
tag's code lacks it (`--all` adds the exempt names and why); its exit 0 is not proof,
since a dotted name whose last part is a common word (`resolve`, `parse`) matches any
released literal. `surface_diff.py` lists public names
removed since the tag that neither CHANGES nor MIGRATION mentions. The extraction lets
agents read and grep the tag's whole tree; `git show "$TAG":path` serves single files.

For coverage, the drafts `.claude/skills/drafts/signature_diff.py` (parameter changes
of the tag's stable functions) and `.claude/skills/drafts/surface_signature_diff.py`
(import-based signatures; pass it the extracted tree, `"$SCRATCH/rel"`) extend
`surface_diff.py`. They are unapproved drafts: invoke each as its header says, and
verify each lead.

## 3. The checks

Checks 1–4 and 8 need probes (§4); the rest read code, git, and the text.

1. **Before-state shipped.** Each "instead of", "no longer", "now", "before", "Renamed
   X", and "Removed X" holds at the tag, on the code path that survives the release.
   A rename holds both ways: X exists at the tag and Y does not. A name an unreleased
   bullet calls new must not have shipped in a public submodule already.
2. **After-state holds at HEAD.** The cited name is public now, at the path the bullet
   cites; the call shape is the real one; the scope ("every", "any module") matches
   what changed, no wider.
3. **A real delta.** A claim no probe can distinguish between tag and HEAD is cut.
   "Already raised, now clearer" is cut, not moved. A removed key HEAD silently accepts
   is "now ignored", never "raises".
4. **Fix origin.** A Fixes bullet's defect must predate the 2026 rewrite. Read the
   v0.67.0 code (`git show v0.67.0:path`); to run it, probe v0.66.0 (§4). A 2026-origin
   fix belongs in the "Defects that earlier 2026 releases introduced" summary (extend
   its class list when the class is missing); a defect introduced and fixed this cycle
   gets nothing; a defensible old behavior is a Change, not a Fix.
5. **Surface coverage.** Every removed or renamed public name, changed public
   signature, enum member, `*Conf` key, CLI command or option, `[project.scripts]`
   entry, and `RIKO_*` variable since the tag has a line, subject to "Not findings".
6. **Released reference points.** Each old name a Changes or Removed bullet cites has
   a released entry naming it; `changelog_refs.py` lists the leads and the first tag
   whose code has each name. Confirm that tag by reading its code (a generic word can
   match something else); never trust the section a released bullet sits in. The fix
   is a backfill in that release. A lead marked `newest=absent` names something the
   latest release no longer has: it was removed before that release, so read the tags
   to find the release that removed it. `changelog_refs.py --cited` covers bullets
   elsewhere that cite an old supported name ("instead of X") the newest tag's public
   `__all__` lists; any other old name there still needs the check by hand.
7. **Section and group fit.** New/Changes/Removed/Fixes/Dev per the INTERNALS order;
   one concept per bullet with no overlap between sections; a property of an
   unreleased feature folds into its Added bullet (no "gained"/"now" delta against a
   state no user saw); a new line is a sub-bullet of an existing group, never a new
   top-level bullet (`NEW GROUP`); released sections use only names that existed at
   their tag (`git show vX:path`).
8. **Summary contrasts.** Every item under a summary bullet ("riko now raises on
   invalid input instead of ignoring it or yielding nothing", "Old → replacement")
   satisfies the summary's own contrast; an item that doesn't gets its own bullet with
   its real before-state.
9. **Size and doc homes.** Mechanism, how-to, and full lists belong in the Cookbook,
   FAQ, DAG_FORMAT, or the docstring; the doc gets the text first, then the bullet
   trims. No behavior users can't observe. Estimate savings only from deleted detail:
   merging bullets keeps every name and saves few words.

## 4. Probing

Install the tag once and reuse its venv:

```bash
python .claude/skills/tidy/release_probe.py "${TAG#v}" PROBE.py --root "$SCRATCH"
```

It prints the venv path; later probes run that venv's `bin/python` from the venv's
folder. For a pre-2026 release add
`--python cpython-3.8-macos-x86_64 --build-pin 'setuptools<58' --build-pin 'cython<3'`
(see `.claude/skills/tidy/SKILL.md` §3.6). Run the same probe at HEAD with
`uv run --active --no-sync --project REPO python PROBE.py` from the probe's scratch
folder: it imports the repo's riko and writes nothing at the repo root.

- Every probe prints `riko.__file__` first: the tag run must not import the repo.
- Show input, tag output, and HEAD output for every claim; only a surviving delta
  keeps a bullet.
- Use local fixtures or a loopback server, never the network.
- Instrumentation HEAD added (a warning, a log line, an attribute) is absent at the
  tag; its absence there is not the behavior's absence. Probe the observable effect.
- `.claude/skills/drafts/changelog-probes/` holds the 2026-11-18 probe kit, one folder
  per section group; reuse and adapt a probe before writing a new one.

## 5. Agents (whole-section accuracy only)

Diff scopes, coverage, fit, and size stay in the main loop. For a whole-section
accuracy audit, run `python ~/.claude/skills/land/require_agents.py` first (on
failure, stop and report its output), then split by section group at about 20–40
bullets each (for example New; Changes to "Renamed"; the rest of Changes; Removed +
Fixes). Spawn them in one message as `subagent_type: "auditor"`, `model: "opus"`.
Each brief opens with the line "Follow `.claude/skills/audit-changelog/SKILL.md`
§3–§4" and gives: the line range, every claim to probe listed one per line, the
tag venv path and extraction path, the verdict vocabulary below, a 100k-token cap,
and "run `date` at the start; report at 10 minutes". Agents never edit repo files.

## 6. Verify and report

Re-verify every WRONG BEFORE, WRONG AFTER, NO DELTA, and 2026 ORIGIN verdict yourself
before reporting it; agents misread before-states (two audits once disagreed on one
bullet). Verdicts:

- **WRONG BEFORE**: the tag did not behave as the bullet says;
- **WRONG AFTER**: HEAD does not behave, or export, as the bullet says;
- **NO DELTA**: tag and HEAD behave alike (cut);
- **2026 ORIGIN**: belongs in the 2026-defects summary, or nowhere;
- **MISFILED**: wrong section, group, or summary;
- **MISSING**: a surface or behavior change with no bullet;
- **NO REFERENCE**: an old name with no released entry (name the release to backfill;
  for a `newest=absent` lead, also the release that removed it);
- **TRIM**: detail with a doc home, or a widow or long line.

Report one finding per line, in `docs/CHANGES.rst` order:
`CHANGES.rst:LINE  VERDICT  claim → evidence (probe input, tag output, HEAD output, or
the git command) → proposed edit`. Lead with the counts: bullets checked, findings per
verdict, words now and words the TRIM findings would save. Hand the findings to
`/triage` to decide; never apply them here.

**Next step.** Unless you are an agent running this task for another skill, end
by naming triage as the next step and where to run it. When the report has more
than about 10 findings or this session's context is past half full, write every
finding in full (title, file:line evidence, the failure, how it was verified,
likely route) to `findings.md` in a fresh `mktemp -d` folder, print its absolute
path, and, if the project has a `/triage` skill,
recommend `/clear` and then `/triage <path>`: triage in the session
that produced the findings tends to defend them instead of re-checking them,
and its reads of gameplans and memories on top of the audit risk a compaction
partway through. Otherwise recommend `/triage` in this session.
If the project has no `/triage` skill, list the findings for the user to fix
instead.

## Traps

- Skipping HEAD: the 2026-11-01 audit checked only before-states, and the 2026-11-18
  probes found claims wrong at HEAD.
- Unprobed summary bullets: a summary written from memory had 7 of 11 items wrong.
- Bullets added after the last sweep skip the tag check unless this audit reruns it;
  `git log -p -- docs/CHANGES.rst` shows when each line arrived.
- Running HEAD's riko when the tag's was meant: check `riko.__file__`.
