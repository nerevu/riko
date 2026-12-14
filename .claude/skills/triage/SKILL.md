---
name: triage
model: fable
description: Decide the disposition of a riko defect or audit finding BEFORE fixing it — find the gameplan phase that owns the behavior, then either fix locally (regression test + CHANGES line) or leave a strict-xfail tripwire for the owning phase. Use when the user asks to triage findings, process an audit, asks "should we fix this now?", "who owns this?", or proposes fixing something that might be owned by planned work.
---

# Triage (ownership before fixes)

The finding is: $ARGUMENTS

When the argument is a path to a findings file (the `findings.md` an audit
wrote for a fresh session), read the findings from it. Before launching any
agent, check for `<path>.claim` beside it, in the same Bash call as the read:

- **No claim:** write one line, `started <ISO time> session <this
  session's transcript id>`, to `<path>.claim`, then go on. Never delete a
  claim file.
- **A `started` line with no `done` line after it:** another session is
  triaging the file, or it stopped partway. Stop without launching an agent,
  and ask with AskUserQuestion. Name the claiming session and its start time.
  Offer two options: wait for that session (Recommended), or take the file
  over, which means appending a new `started` line.
- **A `done` line:** the file is already triaged. Report when it finished and
  stop.

When the report is written, append `done <ISO time> session <id>` to the
claim. To answer "has this file been triaged?", read its `.claim` first and
the session handoff second, since the handoff only changes at /wrapup.

When the input is a brief (an external spec folded into plans, not an audit's
findings file), the `done` line waits for one more file:

- Write `<brief>.awaiting` beside the brief. It lists every item not yet placed
  in a tracked home, each with its intended home. If nothing is left, it says so.
- Never remove or delete the brief while its `.awaiting` file has entries.

riko's gameplans are executable policy: a defect whose correct fix is owned by
a planned phase must NOT be fixed ahead of that phase — an early fix builds an
interim implementation the phase will replace, and may contradict the phase's
exit criteria outright. Triage decides which side of that line each finding is
on. Do not write a fix until the disposition is decided.

## Same session as the audit, or a fresh one

Triage is the skeptical step after an audit, so a session that just argued a
finding is real is a poor judge of it. When /triage is invoked in the session
that ran the audit, choose before step 1:

- **Small audit** (about 10 findings or fewer, context well below half full):
  triage here. Evidence is already loaded, and the fresh search agent below
  covers most of the anchoring.

- **Large audit** (more than about 10 findings, or context past half full):
  ask before triaging. On top of the audit, triage reads gameplans, TOMLs, and
  memories, and a compaction partway through drops rulings already made. Use
  one AskUserQuestion that names the finding count and how full the context
  is, with these options:
  - "Fresh session (Recommended)": write every finding in full (title,
    file:line evidence, observed failure, how it was verified, likely route)
    to `findings.md` in a fresh `mktemp -d` folder, print its absolute path,
    and tell the user to run `/clear` and then `/triage <path>`. Stop there.
  - "Continue here": triage in this session, accepting the anchoring and
    compaction risk.

  Ask even when the audit skill already recommended a fresh session: invoking
  /triage here may mean the user missed that recommendation.

External audits (the GPT reviews) are already independent of the triage
session, so this choice doesn't apply to them.

## Who does what

The main loop does not run steps 1–2 itself: its context is several times
larger than a fresh agent's, so every search turn there costs far more. Run
`python ~/.claude/skills/land/require_agents.py` (on failure, stop and report
its output), then launch one fresh `auditor` agent with `model: "fable"`. The
agent sees none of the conversation, so its brief carries:

- every finding written out in full: its title, the file:line evidence, the
  observed failure, how it was verified, and anything the session already
  learned about its cause. Leave out the audit's severity rating and its
  argument for why the finding matters: the agent re-checks each finding
  without that framing;
- as its opening line, "Follow `.claude/skills/triage/SKILL.md`: steps 1–2
  and the disposition rules of step 3", so `skill_cost.py` attributes the run;
- right after it, "Read that SKILL.md whole with `cat` in your first Bash call,
  together with your first search, and never re-read it in slices";
- the return format, one line per finding: finding → proposed disposition →
  the deciding gameplan line as `path:line` with a short quote (or "no owner
  found" with the grep terms searched) → intended artifact → every caller,
  gate, skill, or check the repair shape would affect, from searches it ran →
  for a local repair, the introducing commit and whether it is past the merge
  point → for a proposed phase-owned finding, the introducing-commit check:
  the reproducer's result, run through a stable entry point, on the tree just
  before the commit where the behavior first went wrong, and at the release tag
  (see the "Ownership test" in §3), and which of its conditions holds, so an
  owned disposition never rests on a reproduction at HEAD alone;
- that it is read-only: it proposes dispositions and never edits;
- the search rules: run `owner_grep.py` once with every finding's terms
  before any other read (see "Find the owner"), and put independent reads
  (several `sed -n` ranges, `git log -S`, a caller grep) in one Bash call;
- last, the self-check, with `<N>` replaced by the number before you launch
  (8 per finding, at most 40; three findings means "24"): "If you pass about
  10 minutes or 100k tokens and the remaining work is mechanical and repeated,
  stop at a consistent point, and report what is done, what is left, and the
  helper script that would speed up the rest. Start every Bash call with
  `echo 'turn K/<N>'; date`, where K counts your tool turns so far. Your
  limit is <N> turns, a hard stop: when K reaches it, finish the finding in
  hand without new searches and report the rest as not triaged." You can't see
  your token count, but you can count turns.

The main loop keeps the rest: writing the disposition list as visible text,
the AskUserQuestion round, launching the implementer agent (see "Apply the
decided dispositions in one agent"), and the final re-run and report. Before
presenting, it may do one targeted read to check a deciding line the agent
cites; it does not redo the search. A finding the agent reports as undiagnosed
goes to /diagnose.

## 1. Understand the finding

The search agent confirms the finding is real and understands its mechanism —
it reproduces it or reads the code path. If the cause is not yet diagnosed, it
reports the finding as undiagnosed: that's a /diagnose job first; triage
consumes diagnosed findings. A CI failure that passes locally usually
belongs to one matrix leg (no extras, or another Python): reproduce it in that leg's
tox env, `tox -e py312 -- pytest --no-cov -q TARGET...` for a bare leg or
`tox -e py313-extras -- pytest --no-cov -q TARGET...` for an all-extras one
(`py312`/`py313`/`py314`, each with or without `-extras`), which syncs it the way CI
does.

## 2. Find the owner

The search agent looks for the phase that owns the behavior, in authority order:

1. `_docs/gameplans/implementation-sequence.md` — the forward order and each
   phase's goal (the first paragraph under its heading) and exit criteria (the
   `<phase>.add`/`.migrate`/`.delete` lead-ins). Exit criteria are binding: a
   `.delete` lead-in saying "no X may coexist" prohibits building X now, even as a
   fix.
2. The topical gameplan in `_docs/gameplans/` (one semantic owner per
   concept) for the target semantics.
3. `_docs/ROADMAP.md` for routing when the owner isn't obvious;
   `_docs/PHASE_CHECKLISTS.md` for what's already done vs. pending.
4. The planning TOMLs (`_docs/gameplans/*.toml`) to find an owning slice by id:
   its edges, dates (`designing`/`started`/`landed`), and riders. The slice's
   prose lives under its `**<id>: <title>.**` lead-in in the gameplan of the same
   name.

Grep the gameplans for the module, concept, and failure vocabulary — owners
are often stated in a phase you wouldn't guess from the file that misbehaves.
Search all five sources for every finding's terms in one call:
`python .claude/skills/triage/owner_grep.py TERM...` (case-insensitive regexes;
use `\bword\b` for short words). It prints hit counts per file, then the
matching paragraphs ranked by terms matched and authority order, each labeled
with its `path:line`, section heading, bold lead-in, and, for a TOML slice, its
prose lead-in. Read anything more in one follow-up call that batches every
`sed -n 'A,Bp'` range. Do not grep these sources one term or one file per turn.

A defect in a dependency (meza, mezmorize, …) that riko works around belongs to
`_docs/gameplans/upstream-fixes.md`: the local workaround is the repair, and it
ships with an entry there plus a check in `riko/cli/_upstream.py` (run by
`manage upstream`) that calls the dependency directly.

## 3. Decide the disposition

- **Local repair** — no phase owns the behavior, or the owning phase has already landed:
  fix now at the root cause, add a regression test (a row in the subject's existing
  table when one has the same shape; see `tests/__init__.py`), add a `docs/CHANGES.rst`
  line only if the defect shipped in the last release and v0.67.0 already had it
  (CHANGES is written against that release; a fix for a defect introduced since gets no
  bullet, and one that first shipped after v0.67.0 is covered by the general **Fixes**
  bullet, per "2026-introduced defects share one bullet" in `_docs/INTERNALS.md`). Run
  the trigger at both tags to decide. No prose journaling. Prove each new test fails on
  the old code with
  `python .claude/skills/triage/fail_first.py --ref <commit before the fix>` followed by
  `-- <test files> -k <selectors>` (it never touches the working tree); a test that
  passes there either guards something else or does not probe the bug. When the fix is
  uncommitted, pass `--old <path>=<pre-fix copy>` per fixed file instead of `--ref`: it
  snapshots the working tree with those files swapped back. When the old tree cannot
  import today's tests, pass `--probe <script>` instead of test selectors: a plain
  script that imports only `riko` and exits nonzero once the bug is fixed; it reports
  caught when its exit status differs between the old tree and the working tree. Name
  the fix's class from `python .claude/skills/tidy/mistake_scan.py --classes`, add the
  fix's ref to that class's `CLASS_HISTORY` refs (or add the class with a probe line),
  then run `mistake_scan.py --rewrap` and `ruff format` on it; the count is derived from
  the refs, where each item before a `;` in a dated group counts, so a note goes after
  the `;`. When an audit probe found the fix, the ref's note ends
  `; found by <class> probe` (the class whose `probe:` surfaced it; the tag is not a
  scanner-miss note, so a ruled class still needs one). An uncommitted fix's ref reads
  `uncommitted (MM-DD <what>)`, and /wrapup fills it once the user commits: with the
  fix's subject ref (`<exact subject> (MM-DD <what>)`) while it is unmerged, or with its
  hash once it is merged; never ask the user to. When the class has a `guard:` and the
  fix falls inside the slice it names, the guard had a hole: add the fix's case as a row
  in that guard test. And when the scanner has a rule for the class, add the pre-fix
  line as a row in `.claude/skills/tidy/test_mistake_scan.py`.

  **Find the commit that introduced the bug before placing the fix.** Use
  `git log -S`/`-G` on the broken line, or bisect with the regression test. When that
  commit is past the branch's merge point (the merge-base with `next` or `main`), the
  fix and its regression test become a `fixup!` of it, whether or not it was pushed:
  - prove the test with `fail_first.py --ref <introducing commit>` (or `--probe` when
    that tree cannot import the test);
  - add no `docs/CHANGES.rst` line and no `CLASS_HISTORY` ref, since the autosquash
    removes the bug from history and nothing would replay or resolve the ref;
  - still add the `test_mistake_scan.py` row when a scanner rule covers the shape;
  - name the introducing commit in the disposition so `/land` targets it.

  Only a bug from a commit at or before the merge point gets a new fix commit with the
  ref above, plus the CHANGES line when the bug shipped in the last release and
  v0.67.0 already had it.

  Code that exists only in the uncommitted working tree is **in-flight**: the user's
  phase work, not yet committed. A fix there folds into that work, with no fixup,
  CHANGES line, `CLASS_HISTORY` ref, or tripwire. To tell in-flight from committed, run
  `bash .claude/skills/triage/inflight.sh FILE NAME...`. A name with `HEAD=0` and
  `added_lines` above 0 is in-flight.

- **Phase-owned** — a pending phase's goal or exit criteria cover it, and the
  bug meets the ownership test below: do NOT fix. Leave a strict-xfail tripwire
  instead (below) and record the finding against the owner in its gameplan if
  it isn't already captured there.

  **A commit that adds a path claims that path works.** The work that broke
  the claim owns the fix, not whichever phase plans to redesign the area. Before
  calling a finding owned, find the commit where the *behavior* first went
  wrong:
  - Run the reproducer on the tree just before the suspected commit
    (`git archive <commit>^ riko | tar -x -C "$(mktemp -d)"`, imported first
    on `sys.path`), and at the last release tag.
  - Drive it through an entry point that exists on both trees: the public call,
    or the stream a helper wraps. Never use the helper that implements the
    behavior today. Helpers are often added to fix bugs, so "wrong since the
    helper was added" proves nothing.
  - When only one path misbehaves, name that path and the commit that added it.

  A finding with no reproducer to run on the old tree can't be called owned yet.
  Treat it as undiagnosed for this check, and say so.

  **Ownership test.** Two cases are owned:
  - Behavior that was wrong, or couldn't be reached, at the release and ever
    since, with no single commit that introduced it.
  - A bug a commit introduced, when at least one of these holds:
    1. **"Correct" isn't defined yet.** No current contract, gameplan line, or
       ruling says what the right behavior is, and deciding it is the phase's
       job. If you can state the expected result from what's already written,
       it isn't owned.
    2. **Every correct fix is the phase's own design.** Any smaller fix would be
       an interim implementation the phase throws away, or would build what its
       exit criteria forbid (that is the "Contradicts the gameplan" case). A fix
       whose behavior carries over into the phase's design isn't interim.
    3. **The bug was a recorded, deliberate tradeoff.** The introducing commit
       accepted the limitation knowingly, under a ruling or with a tripwire
       left at the time. Cite the ruling and ask the user. If no tripwire was
       left, that miss is part of the finding.

  Otherwise the bug is a local repair, even though a phase owns the area: a
  `fixup!` when the introducing commit is past the merge point, a new `[FIX]`
  otherwise.

  These reasons never make a bug owned:
  - A planned redesign of the area.
  - A tripwire being cheaper than the fix.
  - "The phase is next anyway." That keeps the local fix small; it doesn't
    remove it. If the phase slips, the bug ships.

  Weigh release status:
  - An unreleased introducing commit sets the highest bar for "owned", since the
    bug would ship as a new defect.
  - A bug the release already shipped can wait for a nearby phase more easily,
    but it still needs 1, 2, or 3.

  **Guard override:** for silent data corruption, an owned bug still gets a
  refusal guard now when a cheap one exists (raise instead of writing bad data).
  A guard survives the redesign, so it is never interim work. It ships with the
  tripwire.

- **Contradicts the gameplan** — the "obvious fix" builds something a phase's
  exit criteria prohibit (its DELETE list, or an explicit "no X" ruling):
  reject the fix, cite the exact gameplan line, and surface the conflict to
  the user in case the gameplan itself should change.

When a finding splits — part locally repairable, part owned — split it and
handle each part under its own rule.

### Present the dispositions before producing anything

Before writing any fix, test, or tripwire, write the proposed disposition
for every finding as a list (not a table), one line per finding: finding →
disposition → the gameplan line that decides it → the artifact you intend to
produce → for an owned one, the introducing-commit check (the commit where the
behavior first went wrong, or "wrong at the release and ever since") and the
ownership condition that holds. Write it as visible text before the questions,
where it stays in the transcript once the dialog closes; a paraphrase or
summary sentence does not count. This is a hard gate: if the list is not yet
on screen, write it before calling AskUserQuestion, even when every finding
looks obvious.

Below the list, for every finding with a choice to make (a shape, an owner, a
split, a gameplan change), write a short block in this order:

1. **Principle:** the rule the fix must follow, named by what owns the concern
   ("a run owns its resources, and shutdown ends active work before closing
   them"; "planner and executor share one reference grammar"). Cite the
   gameplan or CLAUDE.md line when one states it.
2. **Ideal:** the shape that meets that principle fully, in one or two
   sentences, with its concrete location.
3. Why each other shape falls short of the principle, in one clause each
   (it keeps work running against a failed resource; it only hides the
   symptom). Cost belongs here too, but as a consequence, not the deciding
   reason.

The ideal is the recommendation. When a cheaper shape seems better, say why the
ideal does not fit here (it contradicts a gameplan line, or the principle does
not apply), rather than ranking options by cost alone. The user decides by
design ownership; a list framed only as tradeoffs draws "what's ideal?" and
costs a round.

Before a repair shape is offered, the search agent checks what else consumes
the thing it changes: every caller, gate, skill, or check that reads it. The
main loop lists each one the change affects in that option's description as a
cost. An absolute claim such as "nothing reads X" has to come from a search
the agent ran, not from memory. If a cost turns up after the user has
answered, the main loop stops before applying anything (or before continuing,
if it already has), states the cost, and asks again. Never report it
afterwards as a side note.

Then confirm through AskUserQuestion with **one question per finding**, up to 4 per call
(send further calls for more findings). The dialog hides text written in the same turn
and its preview box truncates, so each question must carry its own disposition: the
question names the finding and the proposed action, the first option is the ideal shape
marked "(Recommended)", with a description that opens with its principle ("Principle: …
Ideal: …"), and the other options are real alternatives (a different shape, defer,
skip), each with the principle it falls short of and what it buys and costs in its
description. Keep any `preview` to a two-line summary. Do nothing until every question
is answered. Never word a question as "above" or "as laid out".

Some findings need more than a confirmation. Ask a dedicated question, with
the ideal shape and its principle listed first as the recommendation and
options that state what each buys, costs, and forecloses, when:

- ownership is genuinely ambiguous — two phases could plausibly own it, or no
  gameplan text settles it and the choice between local repair and tripwire
  is a judgment call
- a local repair has more than one viable shape, or changes user-visible
  behavior or a public surface
- the finding contradicts the gameplan and the question is whether the
  gameplan itself should change
- the split of a compound finding could reasonably be drawn differently

Ask these in place of that finding's confirmation question, in the same
calls (up to 4 questions per call). Clear-cut dispositions with a single
decisive gameplan line need only the confirmation.

### Apply the decided dispositions in one agent

Once every question is answered, the main loop does not apply the fixes
itself. Run `python ~/.claude/skills/land/require_agents.py` (on failure, stop
and report its output), then launch one fresh `implementer` agent with
`model: "opus"` and a self-contained brief:

- as its opening line, "Follow `.claude/skills/triage/SKILL.md` §3 'Apply the
  decided dispositions in one agent'", so `skill_cost.py` attributes the run,
  followed by the same whole-file read instruction as the search agent's brief;
- the decided disposition list verbatim (finding → disposition → deciding
  gameplan line → artifact);
- the exact files and tests to touch;
- the tripwire template from §4, and the fail-first proof command above for
  each regression test;
- the rules: apply mechanical fixes; batch independent edits into single
  turns; and when a repair turns out to touch a caller, gate, skill, or check
  the disposition did not list, stop and report it rather than decide, so the
  main loop can ask again;
- the test rule: make every edit first, then run all the targeted tests and
  fail-first proofs together in one Bash call; after a failure, fix and re-run
  only the failing selectors, and run the full targeted set once more only at
  the end. Never run tests between independent edits;
- last, the self-check from the search agent's brief, with `<N>` replaced by
  10 per disposition, at most 60.

Wait for its report, re-run the fail-first proof and the targeted tests once,
and only then report. The main loop's context is several times larger than a
fresh agent's, so every edit→test turn there costs far more. The agent
inherits the rule above on a cost found after the user has answered: it
reports the cost instead of deciding.

## 4. Tripwires for owned findings

A tripwire is a strict xfail probing the exact failure mode, so the owning
phase cannot land without tripping it:

```python
@pytest.mark.xfail(
    strict=True,
    raises=<the exception it fails with today>,
    reason="<the pending capability, in plain English> is not yet implemented",
)
```

- Probe the *specific* wrong behavior observed (wrong value, wrong exception,
  wrong ordering) — not a vague "this area is broken".
- Word the reason as "<the pending capability> is not yet implemented" (e.g.,
  "lazy async fan-out is not yet implemented"); never a phase code like `R5C` or a
  gameplan path, which are banned from shipped text (`manage lint --terms` flags
  them). The phase code goes in the gameplan note, which names the tripwire's test
  id so a future session finds the contract.
- When the finding is a GitHub issue, its number goes in the owning slice's `issues`
  list in that gameplan's TOML; the gameplan note keeps the rationale and the
  tripwire id but not "GitHub issue #N". When the owning gameplan has no TOML yet,
  say so in the disposition. The tripwire's test id also goes in that slice's
  `flips` list, so `/land`'s `issue_leads.py` can suggest `(closes #N)` when the
  test passes. When an umbrella issue splits across several owners, write a
  `/sync-issues --create` proposal (the `/sync-issues` skill documents the format)
  to a fresh `mktemp -d` folder, with one sub-issue per owned item and the declined
  items in the parent's `comment`. End the report with the one next command,
  `/sync-issues --create` followed by the proposal's real absolute path, the same
  handoff an audit makes when it prints `/triage` with its findings path.
- Place it in the existing test module for that area; follow the placements
  already used for tripwires in `tests/internal/`.
- `raises=` names the exception the probe fails with today (`AssertionError` for a
  wrong value, `pytest.fail.Exception` for a `pytest.raises` that does not raise), so
  a typo or setup error cannot pass as the expected failure; run the test with
  `--runxfail` to see it. `manage lint --tests` fails a strict xfail without it.
- `strict=True` is the point: when the phase lands and behavior corrects, the
  XPASS fails the suite, forcing the tripwire's removal and a real test.

## 5. Report

For each finding: the disposition (local / owned-by-`<phase>` / contradicts),
the evidence line in the gameplan that decides it, and the artifact produced
(fix + regression test, or tripwire + gameplan note).

Don't end on a list of undecided items. If it ends that way, the user feeds
the list back as a new `/triage`, and every leftover then pays for another
search agent and implementer. Before reporting, settle each item still open,
whether it's a question for the user, a cost found during the apply, or a
finding the agent stopped short of, using the same rule as "Same session as
the audit, or a fresh one":

- **Few items, context well below half full:** ask them now with
  AskUserQuestion (the "Present the dispositions" rules apply). Apply the
  answers through the same implementer, resumed with SendMessage, or through
  one new implementer when it has finished. Then report.
- **Otherwise:** write each item in full (title, file:line evidence, what is
  known, what decides it) to `findings.md` in a fresh `mktemp -d` folder. End
  the report by telling the user to run `/clear` and then
  `/triage <absolute path>`, as the one next command.

An item that is undiagnosed goes to /diagnose instead, and the report names
it. A finding that the turn limit cut off counts as open, not as triaged.

When the findings came from a pre-merge review of a phase branch (one of the three
external GPT audits: branch design, branch behavior, whole repository; or
`/deep-repo-audit`), end with the pre-merge status: which reviews are triaged on this
branch, from this session plus the handoff's **Pre-merge reviews** line, each with
its date and the audited sha, and the next step. Name the GPT audits still to run or
triage; once all three are triaged, remind the user to run `/deep-repo-audit` before
merging; once that is triaged too, the merge is next. Triage never launches a review.
A `/sync-issues --create` command, when there is one, still comes last, after
the pre-merge status. When leftovers went to a fresh session, `/triage <path>`
is the one next command. The pending `/sync-issues --create` line then goes at
the end of `findings.md`, so the fresh triage hands it on.
