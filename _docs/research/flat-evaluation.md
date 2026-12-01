# Flat Data and git scraping versus Riko — pattern evaluation

> Research/ADR notebook. A review of GitHub's Flat Data action, Simon Willison's git
> scraping pattern, and his `git-history` tool against Riko's current gameplans, kept
> for rationale and traceability, not as a task list. The gameplans it informed cite
> "Flat" or git scraping inline:
> [artifact-conversion.md](../gameplans/artifact-conversion.md),
> [effects.md](../gameplans/effects.md),
> [feed-monitoring.md](../gameplans/feed-monitoring.md),
> [orchestration.md](../gameplans/orchestration.md),
> [connectors.md](../gameplans/connectors.md), and
> [database-transforms.md](../gameplans/database-transforms.md). Triaged 2026-12-01.

## 1. Executive assessment

Git scraping is a deployment pattern, not a runtime: a scheduled job fetches a source,
writes a file into a Git repository, and commits only when the file changed, so the
repository history becomes the change log. Flat Data packages that pattern as a GitHub
Action; `git-history` turns the resulting history back into queryable data.

Riko already owns every piece the pattern needs: a bounded run under cron
(`orchestration.md` § 4), file writes and codecs (`artifact-conversion.md`), change
detection (`feed-monitoring.md`), and credential redaction (`connectors.md`). Its stance
stays the same: no scheduler (README, FAQ), recurrence left to cron or the host
platform, and no dependency on GitHub as a hosted service (`operations-as-code.md` § 6).
Riko should take the pattern, not the action.

## 2. The reviewed tools

### Git scraping

Simon Willison, "Git scraping: track changes over time by scraping to a Git repository",
2020-10-09. A GitHub Actions workflow on cron `6,26,46 * * * *` runs
`curl <endpoint> | jq . > incidents.json`, pretty-printing the JSON "for diff
readability", then `git add -A`, `git commit -m "Latest data: ${timestamp}" || exit 0`,
and `git push`. The commit fails when nothing changed, so nothing is pushed. Beyond
`|| exit 0` there is no handling of deletions, failed fetches, or partial output.
Follow-ups include a NICAR 2021 lightning talk and `csv-diff` for readable commit
messages.

### git-history

Willison, "git-history: a tool for analyzing scraped data collected using Git and
SQLite", 2021-12-07 (v0.6). For example,
`git-history file ca-fires.db incidents.json --namespace incident --id UniqueId
--convert '…'` builds these tables:

| Table | Holds |
| --- | --- |
| `commits` | commit hash and `commit_at`; also lets reruns resume |
| `item` | the latest version of each item |
| `item_version` | a new row only when an item changed, storing only the changed columns (unchanged columns are null) |
| `item_changed` | which columns changed, since a null is ambiguous |
| `columns` | the column names |

The input must be a JSON list of objects with a unique id. The `--convert` Python
snippet reshapes each file and can drop noisy fields. The post does not describe
deletions.

### Flat Data

`githubocto/flat` (a GitHub Action) and `flat-ui`, both MIT-licensed and archived
read-only on 2026-08-06. A cron-scheduled action fetches a URL or runs a SQL query,
writes the result to a file, and commits only when the file changed, with an optional
Deno postprocess step. A `mask` input keeps secrets out of commits, and its stated
principle is "no orchestrator". Flat Viewer shows the file as a grid with diffs between
commits. Its SQL mode README says "A common use case for this value is connecting your
Flat action to a Heroku database", citing TypeORM issue #278.

TypeORM issue #278 (2017-02, closed): Heroku Postgres requires SSL and rejects plain
connections with `no pg_hba.conf entry … SSL off`. The fixes were `ssl: true` or the
driver `extra` options, `PGSSLMODE=require`, and `rejectUnauthorized: false` for
self-signed certificates, and users repeatedly needed those settable through the
environment or URL rather than code.

## 3. What Riko should borrow

Each idea already has an owner; the triage added a provenance line there rather than a
new workstream.

| Idea | Riko owner |
| --- | --- |
| Commit only when the file changed | `artifact-conversion.md` § 19 `if_changed`; for a git-tracked local file, git's own diff suffices |
| Never commit a partial file | `effects.md` § 12 current gap: an incremental `replace` write truncates first, so until atomic publication lands, commit only on exit 0 |
| Per-key versions and per-column change flags | `feed-monitoring.md` § 9.1 `snapshot_delta` and § 13 `changed(key=, fields=)`; `fields=` covers what `--convert` strips |
| Bounded fetch under cron, no orchestrator | `orchestration.md` § 4 |
| Keep secrets out of commit messages | `connectors.md` § 3.3 |
| Database TLS options settable as data | `database-transforms.md` § 3, owned by the `database-targets` slice |
| Pretty-printed JSON for diff readability | `artifact-conversion.md` § 5: indent is a codec/`Format` option, not a `FileTarget` field |
| Stable column order for diffable CSV | `artifact-conversion.md` § 5 headers-versus-streaming decision (open) |
| A documented git-tracking recipe | `orchestration.md` § 17 O1, written after R5C |

### A. Diff-friendly output

Riko's `records2json` already accepts `indent`, but the file write path does not pass
it, so a `.json` write is a single line and every change rewrites the whole diff. Until
the `Format` option lands, prefer `.jsonl`: Riko writes one sorted-key record per line,
which already diffs line by line.

CSV is the opposite case: the header follows the first record's key order, so a change
in upstream key order rewrites every line. The default order is left open in
`artifact-conversion.md` § 5.

### B. The recipe

Cron or GitHub Actions runs a bounded `run-pipe` or pipeline run that writes pretty JSON
or sorted JSONL, then `git diff --quiet || git commit` only when the run exits 0. Riko
ships no `riko run` command; `run-pipe` is the entry point. The COOKBOOK recipe waits
until R5C replaces the legacy `write` module and the exit-code contract in `cli.md` §
12 lands.

## 4. What Riko should avoid

| Choice | Why Riko shouldn't copy it |
| --- | --- |
| A data viewer such as Flat Viewer | A monitoring dashboard is a `feed-monitoring.md` § 4 non-goal. |
| A Deno or other postprocess runtime | Postprocessing is an ordinary Riko pipeline step; a second scripting runtime adds nothing. |
| A VS Code or YAML workflow generator | Riko does not generate host-platform workflow files; `operations-as-code.md` § 6 keeps runtime semantics off GitHub as a hosted service. |
| Git history as a read source | Out of core, matching the `feed-monitoring.md` § 4 non-goal on provider-specific revision-tree/change-feed models and the § 2 rule against copying provider revision models. Use `git-history` to build a SQLite database, then read that database with Riko. |

Each rejection restates a standing rule, so no gameplan was changed for this table.

## 5. Final recommendation

Git scraping shows how far a bounded run, a diffable file, and a change-only commit go
without an orchestrator. Riko already plans each part; the gaps that matter for the
pattern are diff-friendly serialization options and atomic replace writes. Document the
recipe once those land rather than shipping an action.

Sources reviewed: <https://simonwillison.net/2020/Oct/9/git-scraping/>,
<https://simonwillison.net/2021/Dec/7/git-history/>, the `githubocto/flat` and
`flat-ui` repositories, and <https://github.com/typeorm/typeorm/issues/278>, alongside
Riko's current gameplans.
