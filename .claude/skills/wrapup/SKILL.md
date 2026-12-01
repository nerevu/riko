---
name: wrapup
description: Update riko's internal docs and Claude memory to reflect what landed this session so the user can clear the session without losing state — sweeps _docs/IMPLEMENTED.md, the planning TOMLs (regenerating PHASE_CHECKLISTS.md), the owning gameplan, docs/CHANGES.rst, and memory files. Use when the user says "update internal docs", "update the docs so I can clear", "wrap up the session", "prepare for /clear", "sync the docs", or "handoff".
---

# Wrapup (make the session clearable)

Everything durable from this session must survive a `/clear`: as-built docs,
status trackers, changelog, Claude memory, and the pickup trail. Sweep each
owner exactly once, respecting what each one is allowed to contain.

## Turn budget

Wrapup runs at the end of a session, when the context is already several
hundred thousand tokens. Every tool round trip re-reads all of it, so the cost
of this skill is the number of turns, not the size of the files. Budget: **seven
turns** — tidy setup, tidy launch with the first evidence batch beside it, evidence
after tidy, plan, edits, verify, memory; the report closes the last turn. Structure
the work so each phase is one response:

- **Never read a whole owner file.** IMPLEMENTED.md, CHANGES.rst,
  PHASE_CHECKLISTS.md, and the gameplans are tens of KB each. Use `grep -n`
  and `sed -n 'A,Bp'` for the section you will touch, inside the evidence batches.
- **Batch, don't serialize.** Independent tool calls go in one response: all
  evidence in two Bash calls (one beside the tidy launch, one after its report), all
  Edit/Write calls together, one lint run.
- **Docs and memory only — except tidy.** Wrapup itself never edits code or
  tests and never runs prettify, the test suite, `lint --all`, or
  `check-types` — that is `/land` and `/go` work. The one exception is step 0:
  the tidy subagent fixes code, docs, and tests and runs its own targeted
  checks. Any other code change that seems necessary becomes an open item in
  the handoff, not an edit.

## 0. Tidy (one subagent)

Every agent brief ends with the mid-run self-check: past about 10 minutes or 100k tokens
with mechanical, repeated work left, stop at a consistent point, run the gates, and
report what is done, what is left, and the helper script that would speed up the rest
(run `date` at the start and between items). About 10 minutes in, send it a non-stopping
status ping; pause one that is grinding, build the script, then resume it. When an agent
finishes, inspect any scripts it wrote for itself (scratchpad, `/tmp`, new untracked
files) and decide for each: promote it to a shared helper, fold it into an existing one,
park it in `.claude/skills/drafts/` as an unapproved candidate, or drop it. A dropped or
folded script moves to `.claude/skills/disposed/`, which is git-ignored and cleared only
by the user (agents never delete it); report the verdict.

First, one setup Bash call runs `python ~/.claude/skills/land/gates.py check tidy` and
`python ~/.claude/skills/land/require_agents.py` together. When `check tidy` exits 0,
tidy already ran on this exact tree (in this or another session): skip the agent and
report "tidy current". When `require_agents.py` fails, stop and report its output.
Otherwise, in the next response, launch one fresh `implementer` agent with
`model: "opus"` (not a fork — it needs only the diff, not this session's context; pin
the model so it never inherits a Fable session's) with: "Follow
`.claude/skills/tidy/SKILL.md` in the repo at the current working directory; `/wrapup`
is the caller; run `python ~/.claude/skills/land/gates.py scope tidy --leads` as your
first call after reading the skill. You cannot ask the user: apply mechanical fixes, and
return phase-owned findings and framed judgment questions instead of deciding them." The
agent reads that file itself. Never `cat` or `Read` the tidy skill in the main loop: at
200k context that costs several times what the agent's own read does, and the
measurement tooling attributes the agent run by the `Follow` line, not the pasted body.

In the same response as the Agent launch, run step 1's tidy-independent evidence (one
Bash call beside it). Only the tree-dependent evidence waits for tidy's report, so it
sees the tidied tree. Tidy's judgment questions join step 2's single AskUserQuestion
call; its phase-owned findings and "tidy edits not yet through the full suite" (when it
edited anything) go in the handoff for the next `/land`. If tidy reports nothing to
tidy, move on.

## 1. Gather evidence (two Bash calls)

Reconstruct the session's real outcome from evidence, not recollection, in two
command batches: one beside the tidy launch, one after tidy's report. When tidy is
current, run both as one call in the turn after the setup call.

- After tidy: `git status --short` and `git diff --stat` (staged and unstaged).
- Beside the launch: `git log --oneline -8`.
- Beside the launch: the scanner's recall on this release's fixes,
  `bash .claude/skills/tidy/replay_fixes.sh $(git log --format=%h
  $(git describe --tags --abbrev=0)..HEAD --grep='^\[FIX\]')`. Report each fix it
  marks `unexplained` or `uncited` as a scanner miss: a candidate rule, or a `;` note
  on its ref / a probe line for its class in `mistake_scan.py`'s `CLASS_HISTORY`. Run
  `python .claude/skills/wrapup/repoint_hashes.py` beside it: it repoints every doc
  and memory citation (the memory directory is its default `--paths`) a rebase or fold
  rewrote, then runs `mistake_scan.py --remap`, which does the same for
  `CLASS_HISTORY` and writes each listed fix's hash over the `uncommitted (MM-DD
  <what>)` ref that describes it. Place each ref `--remap` prints by hand (a fix folded
  into a non-`[FIX]` commit), then run `python .claude/skills/tidy/mistake_scan.py
  --unclassified` and cite each fix it still lists in a class or `NON_BEHAVIORAL`.
- Beside the launch: pending fixups,
  `git log --format='%h %s' HEAD --not --remotes`. Each
  `fixup! <subject>` line names its target by subject. A target may already be
  pushed, so find it in `git log --format='%h %s' HEAD`, not in that range; the
  oldest target is the base for step 5's rebase line.
- Beside the launch: the suite count, `python ~/.claude/skills/land/gates.py summary
  test` (the last `/land` suite pass, from any session) and `grep -n '^Suite:'
  _docs/PHASE_CHECKLISTS.md`.
- After tidy: for each owner you expect to touch, the relevant section only:
  `grep -n` for the slice/phase/feature names in `_docs/IMPLEMENTED.md`,
  `_docs/PHASE_CHECKLISTS.md`, the owning gameplan and the planning TOMLs
  (`_docs/gameplans/*.toml`), `docs/CHANGES.rst` (top entry block), and
  `_docs/ROADMAP.md`.
- Beside the launch, on a phase branch (skip on `next`): the merge evidence, the
  branch's size since its merge point beside the last five phase merges into
  `next` (the command after this list).
- Beside the launch: the memory index (`MEMORY.md` is already in context — grep the
  memory directory only for the specific file you will update) and the current
  `session-handoff.md`.
- Beside the launch: `grep -n` in `~/.claude/skills/riko/references/` for the
  symbols/paths the session changed, plus the "Snapshot basis" line in
  `current-state.md`.

The merge evidence command:

```bash
mb=$(git merge-base next HEAD); echo "$(git branch --show-current): $(git rev-list --count $mb..HEAD) commits since $(git log -1 --format=%ad --date=short $mb),$(git diff --shortstat $mb HEAD)"; git log --first-parent --merges -5 --format='%h %ad %s' --date=short next | while read h d s; do echo "$d $s: $(git rev-list --count $h^1..$h^2) commits, from $(git log --reverse --format=%ad --date=short $h^1..$h^2 | head -1),$(git diff --shortstat $h^1 $h)"; done
```

Distinguish landed work from discussed-but-not-done work — only the former
goes in status docs; the latter belongs in a gameplan or memory as an open item.
If `git diff` shows changes this session didn't make (another session's
in-flight work), do not describe them in status docs and do not "fix" their
in-progress doc edits — note the overlap in the report instead.

## 2. Plan every write (one turn, no tools)

Decide, per owner, one of: **update in place**, **add**, or **already
current**. Writes are not safely repeatable, so the evidence decides:

- If the fact is already recorded, update it in place or leave it — never
  append a second entry saying the same thing. Duplicate CHANGES lines and
  re-described IMPLEMENTED paragraphs are the failure mode.
- Docs updated during the work count. If an owner was already updated as part
  of the session's work, it is done — verify it's accurate, don't re-sweep it.
- A fully-current owner is a valid outcome — report it as "already current".
- Skip the riko-skill snapshot update if the basis is already at HEAD and the
  sections describing what changed are accurate.

Owner semantics — each concept has one owner, update it there and nowhere else:

- **`_docs/IMPLEMENTED.md`** — the as-built companion: what ships and where it
  lives; landing status lives in the planning TOML. New/changed behavior and
  mechanism notes go here (this is where "how it works" lives; docstrings state
  only what the caller gets).
- **Planning data (`_docs/gameplans/*.toml`)** — authoritative status. Status,
  landing dates, order, and next-up are derived, never written: set a slice's
  `designing`/`started`/`landed` date (or a decision's `settled`) in the owning TOML,
  add or edit the `**<id>: <title>.**` lead-in in the gameplan for a new slice or
  decision, then run `uv run --active python -m riko.cli.manage codegen --planning`.
  Never hand-edit a `<!-- planning-* -->` block; no prose narratives.
- **`_docs/PHASE_CHECKLISTS.md`** — generated status tables plus done-phase
  summaries. Its `Suite: **N passed / M xfailed**` line takes the counts from the
  recorded test summary whenever they differ; when no summary is recorded,
  leave the line and say so in the report.
- **The owning gameplan in `_docs/gameplans/`** — update the slice's prose
  (its status comes from the TOML) and any decisions made this session that refine
  the target. If a decision
  contradicts a gameplan, reconcile explicitly rather than leaving both
  versions standing — and the reconciliation is the user's call, not yours:
  ask with AskUserQuestion which side is authoritative (keep the gameplan and
  record the session's deviation as an open item, or amend the gameplan to
  the new decision), with a recommendation listed first. The same applies
  when it is unclear whether something counts as landed or merely discussed:
  ask rather than guess which status doc it belongs in. Batch every such
  question into a single AskUserQuestion call in this phase.
- **`docs/CHANGES.rst`** — user-observable changes only. No private
  implementation-move journaling; internal refactors don't get entries. When the
  session changed a public `__init__.py`, run
  `python .claude/skills/wrapup/surface_diff.py`: it exits 1 and names each public
  name removed since the last release tag that neither `CHANGES.rst` nor
  `MIGRATION.rst` mentions; add each one to the release's old→new rename list or its
  removal bullet. To check a "before" claim against the last release, run
  `python .claude/skills/tidy/release_probe.py VERSION PROBE.py`: it installs that
  release in a fresh temp folder, runs the probe there, and prints the venv path.
- **`_docs/ROADMAP.md`** — only if routing/ownership itself changed.
- **riko skill snapshot** (`~/.claude/skills/riko/references/`) — only if the
  session changed something the references describe (API surfaces, node/edge
  families, module locations, invariants, validation commands). Edit the section
  that describes the changed fact in place — rewrite or delete the stale
  statement — then set the "Snapshot basis" line to HEAD, the date, and the gate
  results. The basis line holds only those three things: never append session
  notes or "supersedes any conflicting statement below" text to it, since a
  reader who jumps to one section then gets the stale version. A stale snapshot
  confidently misleads sessions without live repo access.

Hard rules:

- **No fix journaling.** A bug fix is a regression test plus a CHANGES line,
  never prose in CLAUDE.md or `_docs/`. An unguarded invariant gets a test,
  not documentation of the trap.
- **No transient references.** Stable UPPERCASE `_docs/` files and CLAUDE.md
  must not cite untracked lowercase scratch docs; gameplans are exempt.
- **CLAUDE.md** changes only for durable cross-cutting invariants or new
  vocabulary — rare.

## 3. Apply the doc edits (one response)

Issue every Edit for `_docs/` (planning TOMLs included), `docs/CHANGES.rst`, and
the skill snapshot in one response; when a TOML or lead-in changed, run
`manage codegen --planning` in the step-4 Bash call before the lint. Each edit
anchors on the exact lines the evidence batch showed; if an anchor is uncertain, widen
the grep in step 1 rather than reading the file.

## 4. Verify (one Bash call)

Run `uv run --active python -m riko.cli.manage lint --docs` and fix what it
flags. The docs model is lint-guarded; a wrapup that fails docs lint is not
done. A fix here is one extra Edit response followed by one re-run.

## 5. Update memory and leave the pickup trail (one response)

Write or refresh memory files and the `MEMORY.md` index together, in one
response, for durable facts a fresh session needs: what landed and where,
decisions with their why, open items with their owning gameplan. Update
existing memories rather than duplicating; convert relative dates to absolute;
don't record what the repo already documents.

Update the rolling handoff memory (`session-handoff.md`, indexed once in
`MEMORY.md`). Several sessions may share it, so it holds **one section per
slice in progress**, each headed `## <slice name>` with its branch, HEAD, and
date. Rewrite only this session's section (add it when missing); leave other
sections as they are, except to drop one that the step-1 evidence shows has
landed with no successor work. A shared preamble above the sections holds only
what is true of the whole tree (pending autosquash, unpushed commits, the Docket). Each
section describes only its current frontier, not history:

- **Where work stopped**: the slice in progress, its owning gameplan/phase,
  and the last completed step.
- **The exact next action**: concrete enough to start cold — the file, the
  function, the command, the failing test. "Continue R4B" is useless;
  "implement `_prepare_execution.build_plan` per execution-semantics §X, then
  unxfail `test_prepare_execution.py::test_plan_ordering`" is a pickup point.
- **Open decisions awaiting the user**, stated as questions with the options
  already framed.
- **Traps discovered but not fixed** — anything the next session would
  otherwise rediscover the hard way, including any code change wrapup
  identified but deliberately did not make.
- Dates absolute, never relative. If everything landed clean with no
  successor work, remove this session's section and say so in the report.

The preamble also carries a **Docket** list: the next three items of work across the
whole tree, in order, each with its owner (gameplan section, handoff section, or tracker
row) and the test or xfail it flips. Derive it from the evidence, not recollection: open
next actions in the handoff sections first, then the generated next-up block
(`<!-- planning-next -->`) in `_docs/gameplans/implementation-sequence.md`. Below it,
a **Suggested command** line: the one prompt to paste after `/clear` that starts docket
item 1 cold (a skill invocation such as `/go …` or `/triage …` with the file, function,
or test named).

**Merge check.** On a phase branch, judge from the step-1 merge evidence whether the
phase should merge into `next` soon. No threshold decides it; weigh: the phase's
planned work has landed (its slices are `landed` in the planning TOMLs, or the
`planning-next` block has moved past them); the next docket items are post-merge work
or start a new concept; the branch's commits, days, and diff size have reached the
recent phase merges the evidence lists. When a merge is due, the pre-merge review
sequence becomes docket items in their place in the order (after `/land` when the
tree is uncommitted). The user runs every review; wrapup never launches one:

1. The three external (ChatGPT) audits of the pushed HEAD: a design audit and a
   behavior audit of `next...<branch>`, and a whole-repository audit. Push first
   when commits are unpushed.
2. `/triage` of each audit's findings.
3. Only once all three are triaged: `/deep-repo-audit`, then `/triage` of its
   blockers.
4. Rebase the branch onto the latest `Merge branch … into next` commit and merge it
   into `next` with `--no-ff`, branch named.

Track the sequence in a **Pre-merge reviews** line in the handoff preamble, one
entry per review with its state (`pending`, `triaged <date> @ <sha>`): this
session's `/triage` reports and the triage memories' audit headings fill it in.
Name only the next undone step as the docket item, and make it the Suggested command
when it is docket item 1 (a GPT audit is a step for the user to run outside Claude,
so then the Suggested command is the next Claude step after it). Drop the line once
the branch has merged.

Keep the handoff's `MEMORY.md` line and `description` a one-line summary of all
sections (slice names and dates), not just this session's.

In the same response, run `python .claude/skills/wrapup/memory_audit.py` and fix
any dangling link, unindexed file, or broken frontmatter it reports. Beside it, run
`python .claude/skills/wrapup/memory_drift.py`: each line is a feedback memory whose
key terms are missing from the shared instruction files. Leads only: list new ones
in the report as candidates to promote into CLAUDE.md, a `_docs/` standard, or
`tests/__init__.py`, and promote none without the user. Claude
Code loads only the index's first 200 lines or 25KB, and warns from about 140
lines; the audit's ranking shows which files hold the most history. If
the index reaches 140 lines or 18KB, merge related topic files before ending,
down to about 120 lines so the next few sessions have room: same-phase
memories into one file per phase, same-date triage memories into one file per
date. A merged file holds rulings, rejected alternatives, and traps only, each
under a `## <old slug>` heading; mechanism the repo documents stays out. Give
it a `description` that covers every absorbed fact and rewrite `[[old-slug]]`
links to the merged slug. Never delete the old files; `mv` them into the
`memory-archive/` folder beside the memory directory (outside it, so recall
never reads them) and list them in the report.

If step 1 found pending `fixup!` commits, issue in the same response one Bash
call that puts the autosquash line on the clipboard with `pbcopy`:

```bash
git rebase -i --autosquash --autostash <oldest-target>~1
```

`--autostash` lets it run while wrapup's doc edits are still uncommitted. When
a target was already pushed (`git branch -r --contains <target>` is non-empty),
the rebase rewrites published history: append `&& git push --force-with-lease`
to the clipboard line and say so in the report. In
the handoff, record the fixups as "pending autosquash" with that line, so a
session that starts before the user runs it knows to. The next `/land` or `/wrapup`
repoints the hashes the autosquash rewrites automatically, in docs and memory alike, so
the handoff never lists repointing as a user step. When `/land` handed over a
fold-only chain (`git reset --keep <tip>` with no plan steps after it) and the user has
not run it yet, that tip already squashes the pending fixups: put that chain on the
clipboard instead of the autosquash line, and record it as the pending handover. A
chain that resets to a fold tip and then runs plan steps leaves the autosquash here as
usual.

## 6. Report

End with a short manifest: tidy's fixes and open findings, on a phase branch the
**merge check** (due or not yet, with the commits/days/diff numbers and the reason; when
due, the next pre-merge review step: the GPT audits still to run or triage, or
`/deep-repo-audit` once all three are triaged), the **next three docket items** (as
recorded in the handoff preamble, each with its owner), the **suggested command** to run
after `/clear` (in a code block, ready to paste), each file updated and the one-line
reason, anything deliberately not updated (and why), the number of turns used against
the seven-turn budget, and confirmation the session is safe to clear, a reminder (when
the planning TOML or a lead-in changed) to push and then ask Claude to regenerate
(`manage codegen --progress`) and republish the progress view, and any
**script candidates**: candidates come from the main loop as much as from subagents: any
helper script written this session into the scratchpad or `/tmp` (inline heredoc scripts
included), any scan, count, or cross-check run by hand three or more times, and any
subagent whose completion notice shows a long run (roughly 10+ minutes or 50+ tool
calls) on mechanical, repeatable work or that wrote its own helper scripts (slicing or
replaying diffs, rebuilding tables, bulk renames, rehearsing commits, auditing memory).
Name each one's task, duration, and tool count, and the script it suggests (name,
inputs, outputs, and home, such as beside the skill that launched the agent). Propose
them only; build one when the user agrees. Save each candidate's draft (or the agent's
own script) in `.claude/skills/drafts/` with a header docstring (purpose, inputs,
outputs, origin date), and cite that path in the report and handoff. Then put every
draft saved this session to the user with AskUserQuestion — promote (as a skill helper,
a basedpyright/lint gate, or a new lint module), defer with a trigger, or drop (a
dropped or folded draft moves to `.claude/skills/disposed/`, never deleted) — with
measured numbers from running it, and record the ruling in the handoff; a saved draft is
never left undecided. Parked drafts get the same question once they age: add the five
oldest files that `find .claude/skills/drafts -maxdepth 1 -type f -mtime +14` lists, and
`touch` each one deferred so it returns 14 days later.
Judgment work (design, review, triage) is never a candidate. When fixups are pending,
the manifest's last line is the rebase step: the user runs the clipboard line (shown for
reference) only now, after wrapup has finished. `/land` deliberately leaves this step to
wrapup.
