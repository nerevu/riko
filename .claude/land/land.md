# riko land steps

riko's steps and rules for `/land`. The shared skill (`~/.claude/skills/land/SKILL.md`)
applies each section at its phase; `$G` is `~/.claude/skills/land/gates.py`, and
`<manage>` is `uv run --active --no-sync python -m riko.cli.manage` (the `manage` entry
point can collide with mezmorize's).

## Before the gates

### Upgrade dependencies

`manage upgrade --daily` (not wrapped: `--daily` is its own once-a-day marker)
re-resolves `uv.lock` to the newest allowed versions and syncs the active
environment, so a new ruff, basedpyright, or runtime release breaks here instead of in
CI (CI installs the lock with `--locked` and never upgrades). A `uv.lock` diff is
part of the change — keep it, and name upgraded packages in the report. If an
upgrade breaks a gate, fixing the code is the default; holding a package back is a
judgment call for the user. `--daily` makes it a no-op when a full upgrade already
succeeded today, so always run it; never skip it by recollection. The command
itself runs in the setup call below.

### Sync the upstream fixes

When the locked version of any dependency with an entry in
`_docs/gameplans/upstream-fixes.md` changed (`git diff -- uv.lock` shows a new
version, from the upgrade or from the change itself), sync that file before moving
on; the user never edits it by hand. Run:

```bash
uv run --active --no-sync python -m riko.cli.manage upstream
```

For each `fixed` line: raise that dependency's floor in `pyproject.toml` to the
locked version (users on an older version still need the workaround), delete the
workaround the entry names, its check, and the entry, and re-run that area's
tests. Then update the entry header's floor line, and set each remaining entry's
**Upstream branch/PR** line from `git -C ~/Documents/Projects/meza branch -a` and
`gh pr list -R reubano/meza` (a merged or deleted branch reads "none yet" again).
Name every deleted workaround in the report.

### Setup call

One Bash call runs, in order:

```bash
uv run --active --no-sync python -m riko.cli.manage upgrade --daily
python .claude/skills/wrapup/repoint_hashes.py
python ~/.claude/skills/land/gates.py run prettify
python ~/.claude/skills/land/gates.py run codegen   # only when codegen applies
python ~/.claude/skills/land/gates.py check tidy
python ~/.claude/skills/land/require_agents.py
```

Prettify and codegen go before tidy so they never write a file tidy is editing, and
before `check tidy` so the check judges the tree they left; nothing records tidy here.
`repoint_hashes.py` repoints any memory citation an autosquash or rebase rewrote, so the
user never does; memory lives outside the repository, so there is no repoint commit. In
the repository it never edits a tracked citation of a dead or unmerged commit; it
reports each one and exits 1. Rewrite that citation without the hash (a description or
a date), never repoint it to another unmerged sha, and rerun the setup call.
`mistake_scan.py --remap` cites unmerged fixes in `CLASS_HISTORY` by subject, which a
rebase keeps; it swaps in the hash once the fix is merged. It also exits 1 for a
citation nothing resolves (a memory hash, a `CLASS_HISTORY` subject matching no single
commit, or a `CLASS_HISTORY` hash of an unmerged commit): resolve that line (rewrite it
as an `old → new` record, which it keeps, describe the dropped commit, or cite the
reworded subject) and rerun the setup call. When `require_agents.py` fails, stop and
report its output (the user-level agent definitions are missing).

## Gates

### Per-file checks

A work order or targeted fix checks only the files it touched, with these commands, and
never runs a whole-tree gate (`lint --all`, `lint --check-types`, `manage test`,
`manage codegen --all`, or a whole-tree `prettify`):

```bash
uv run --active --no-sync python -m riko.cli.manage prettify -w <file>  # once per touched file
uv run --active --no-sync pytest -q --no-cov -p no:cacheprovider <files>
uv run --active --no-sync basedpyright <files>
uv run --active --no-sync ruff check <files>
```

### Tidy and the gate run

Tidy runs `.claude/skills/tidy/SKILL.md` over the change in a fresh `implementer`
subagent (`model: "sonnet"`), never as an in-loop grep pass. Tidy is the one agent
on Sonnet: its rules are mechanical, the gates check its edits, and it hands judgment
calls back instead of deciding them. Prettify runs in the
setup call before it; lint and both type gates run in the background beside it.

- When `check tidy` exits 0, skip the agent (tidy already ran on this tree, in any
  session) and run `python $G all [--codegen]` in the foreground.
- Otherwise, in the next response, launch the agent and, in the same response,
  `python $G all --read-only` with `run_in_background`. The brief opens "Follow
  `.claude/skills/tidy/SKILL.md`; `/land` is the caller, so skip its verify and
  record steps; run `python ~/.claude/skills/land/gates.py scope tidy --leads` as
  your first call after reading the skill", and the agent reads that file itself as
  its first action. The leads come from `.claude/skills/tidy/leads.py`. Never `cat`
  or `Read` the tidy skill in the main loop: at 200k context that costs several
  times what the agent's own read does, and the measurement tooling attributes the
  agent run by the `Follow` line, not the pasted body. The brief ends with the
  mid-run self-check. Afterwards, park a script it wrote in `.claude/skills/drafts/`
  or move a dropped or folded one to `.claude/skills/disposed/`.
- Its mechanical fixes join the change while the background gates run, so those
  gates may end `pass (unrecorded)` or rerun after tidy's edits (a changed tree
  invalidates their markers); that is expected, not a failure.
- Once tidy has reported, run `python $G record tidy && python $G all [--codegen]`
  in the foreground with nothing else beside it, because it contains the suite.
  With no tidy edits only the suite runs; with edits only the stale gates rerun
  before it. Tidy's judgment questions go to the user now, and findings a planned
  phase owns go through `/triage`.

On a tree tidy already covered, run `python $G all [--codegen]` once, the same way.
After any change to a gate's command, `python benchmarks/gate_bench.py` times the
read-only gates serially and side by side.

### What each gate never reads

Tidy, lint, and prettify read everything (Ruff and rumdl). The two type gates read only
`*.py`, `*.pyi`, `pyproject.toml`, `uv.lock`, and `typings/` outside `.claude/`. The
suite and `uncovered` skip `.claude/`, `_docs/`, `.github/`, the root `*.md` files,
`docs/`, and `README.rst`. The `doctests` gate reads only `docs/` and `README.rst`:
`.claude/land/doc_tests.py` reruns the doctests of just the files changed since it last
passed, so a docs edit (a `CHANGES.rst` line included) never reruns the suite, while a
code change reruns the suite, which still collects every doctest. The rest, codegen
included, skip only `.claude/` (codegen rewrites generated blocks in `_docs/` and
`CLAUDE.md`). So a skill edit reruns only tidy, lint, and prettify, and a prose edit
never reruns the type gates.

### Prettify

Prettify is always first. Never hand-fix formatting-class lint errors — formatting is
prettify's job, before any linter runs. Prettify carries tidy's mark
(`carries = "tidy"`) to the tree it leaves when tidy was marked on the tree it started
from; a skipped prettify leaves the mark alone. Tidy skips its own prettify and record
under `/land`, so once land has recorded tidy after its report, a format-only change
does not reopen tidy's scope for the next session, and a prettify before tidy has run
marks nothing.

### Codegen

If the change touched anything with a generated artifact (configs, module
names/ids, API surface blocks, pipeline fixtures, the planning TOMLs
`_docs/gameplans/*.toml` or their Markdown lead-ins, which regenerate the
`<!-- planning-* -->` blocks), pass `--codegen` to `all` and check `git diff` on
the generated files. A diff there is part of the change, not noise — keep it.
Never hand-edit generated files.

### Lint

`<manage> lint --all` already runs Ruff, rumdl, the RST, docs, docstring, terms,
literals, deps, bindings, tests, basenames, qualified-any, helpers, ownership,
pylint, and module-lines checks, actionlint, YAML, and every import contract, so do
not rerun `--docs`, `--docstrings`, `--terms`, `--literals`, `--deps`, `--bindings`,
`--tests`, `--basenames`, `--qualified-any`, `--helpers`, `--ownership`, `--pylint`,
or `--module-lines` separately. It does
**not** run the type gates. When a ratcheted check that prints its sites as
`path:line:` (the `--tests` ceilings) trips, pipe that check's output to
`python $G scope lint --new-sites -`.

### Tests

Once the suite passes, copy its counts from `python $G summary test` onto the
`Suite: **N passed / M xfailed**` line of `_docs/PHASE_CHECKLISTS.md` when they differ
(the suite skips `_docs/`, so its marker stays valid), then rerun `python $G all`,
which reruns only the gates that read `_docs/` (prettify, lint). `/wrapup` never edits
the line.

Run targeted tests for the touched area first while iterating, then the full suite
before declaring ready — in the foreground and alone: no other pytest or `manage`
gate may run beside it, because its thread/pool timing tests and the ~25s run
degrade under CPU contention, and its own data folder isolates only the coverage
file. Doctests are tests here — doc examples run under pytest. `--ratchet` fails
when the run leaves more statements uncovered than the ceiling in `pyproject.toml`
(`[tool.riko.coverage] uncovered`): cover the new or newly-unexecuted lines rather
than raising the ceiling (raising it is a judgment call for the user). To find
them, run this alone, like the suite:

```bash
python $G run uncovered --lock -- python .claude/land/diff_uncovered.py --baseline-ref HEAD
```

It lists the change's uncovered lines and each file whose missing count moved,
which catches a line outside the diff that lost coverage. It exits non-zero when
any changed line is uncovered. Never read the repo-root `.coverage`; it can be
stale. When the suite lowers the ceiling, that `pyproject.toml` diff is part of the
change — keep it. The ceiling is measured in the full dev environment
(`--group dev --all-extras`, Python 3.12).

### Types

Always run both type gates, `check-types` and `verify-types` (neither is part of
`lint --all`): an internal change (for example a base class whose types come only
from local `typings/` stubs) can drop downstream type completeness without touching
an exported surface.

## Commit plan

- Take a bug's introducing commit from the `/triage` disposition when there is one.
- A pushed fixup target means `/wrapup`'s handover line ends with a force push.
  `/wrapup` hands over the autosquash as its very last step; after a fold's
  handover, which starts at the squashed tip, its separate autosquash is needed only
  for working-tree fixups.
- Generated files (tier indexes, API-surface blocks, verb tables, planning blocks)
  go with the step whose source change regenerates them.
- The `Suite:` line in `_docs/PHASE_CHECKLISTS.md` goes with the step whose tests
  moved the count, else a fixup of the commit that last wrote the line (the target
  the mapper offers).
- The coverage-ratchet line in `pyproject.toml` goes with the step whose tests or
  code moved it: `diff_uncovered.py --baseline-ref HEAD` names each file whose
  missing count changed.
- The rehearsal's build checks are ruff's undefined/unused names and
  `import riko`; `--full-checks` adds `lint --all`, `--verify-types`, and
  full-project basedpyright; `--tests` runs the suite with the ratchet.

## Report

- House tags: `[NEW]`, `[DEV]`, `[DOCS]`, …, where `[DOCS]` means user-facing docs
  only, and `_docs/`, `CLAUDE.md`, and skills take `[DEV]`.
- Gate results include the suite count (`python $G summary test`).
- Say that the autosquash waits for `/wrapup`, unless a fold's handover already
  squashed it.
- On a phase branch, end with a one-line merge reminder when the phase looks ready to
  merge into `next`: its planned slices have landed, or the handoff Docket
  (`session-handoff.md`) lists the merge, or the branch has grown to the size of recent
  phase merges (`git rev-list --count $(git merge-base next HEAD)..HEAD` against the
  last few `Merge branch … into next` commits). The reminder names the next undone
  step of the pre-merge review sequence, read from the handoff's **Pre-merge
  reviews** line (`/wrapup` step 5 owns it): push, then the three GPT audits (branch
  design, branch behavior, whole repository) and `/triage` of each; only once all
  three are triaged, the user's `/deep-repo-audit` and `/triage` of its blockers; then
  the merge. `/land` never launches a review.
- Script candidates include the tidy agent. Save drafts in `.claude/skills/drafts/`;
  a dropped or folded draft moves to `.claude/skills/disposed/`, which is
  git-ignored and cleared only by the user, never deleted by an agent. A promoted
  draft may become a skill helper, a basedpyright or lint gate, or a new lint module.
  A deferral follows `/wrapup` step 6's bounds: an event trigger, at most two
  deferrals, and the draft's `Deferred:` header line updated.
