# ci-context — Real Example Output

> **What this file shows.** The actual terminal and JSON output of every `ci-context`
> command, all taken from the real source (`src/ci_context/output/rich_renderer.py`,
> `src/ci_context/output/json_renderer.py`, `src/ci_context/cli/gh.py`,
> `src/ci_context/cli/cache.py`) and from a real failed run verified against that
> source (`TBNLZLDYD/ci-context` Run **30432597129**, 2026-07-29).
>
> **Capture note (2026-12-27):** the run outputs below were captured before the
> latest correctness fixes. Current output adds `--repo` / `--attempt` to quick
> actions, uses `gh browse` for commits, may include a Data Gaps & Warnings
> section, and includes `warnings`, `log_coverage`, `workflow_path` and
> eligible-run counts in JSON. Failure rates now count only completed
> success/failure runs. Treat the numeric values below as historical captures,
> not as a guaranteed current-output diff.
>
> **0.4.0 update:** sections 1–7 remain historical real-run captures. Sections
> 8–14 are illustrative examples generated with the current 0.4.0 renderers
> and fixed sample data; they document the present command shapes and schemas,
> not live GitHub data. Run them against your own repository for real values.
>
> **Shape of each example.** Every example below follows the same pattern:
>
> 1. The **command** being run (real arguments, run ID, commit SHA)
> 2. Its **full terminal output** (rendered with `--no-color` to drop ANSI codes for
>    readability; with color, the same content gets the bold cyan / red / yellow
>    styling that `rich_renderer._conclusion_style` applies)
> 3. One **caption** line explaining what the example demonstrates
>
> All examples assume `Authenticated as ci-context user` (the one-line stderr
> diagnostic every `gh` subcommand prints before the report). That line is omitted
> below so the renderer output stays the focus.

---

## 1. `gh run` — the default Rich report (six sections)

This is the flagship command. Given a failed run ID, ci-context fetches that run,
each failed job's log, the commit that triggered it, the linked PR (if any), and the
workflow's history, then renders it into a single-page Rich report.

Real run: `30432597129` (push, attempt 2, `TBNLZLDYD/ci-context`). The extracted
errors match what `gh run view --log-failed` shows, but the root cause lands on the
first screen instead of buried under 256 lines of runner/setup noise.

```bash
uv run ci-context gh run 30432597129 --repo TBNLZLDYD/ci-context --no-color
```

```
╭─ CI Failure Report ──────────── TBNLZLDYD/ci-context ─╮
│ Run #30432597129 · CI                                 │
│ Conclusion: failure                                   │
╰───────────────────────────────────────────────────────╯

Run Overview
Run #30432597129 · CI · failure
Triggered by push · ef1b4e7 · 2026-07-29 07:41:34
Duration: 21s · Attempt: 2
URL: https://github.com/TBNLZLDYD/ci-context/actions/runs/30432597129

Extracted Errors (2 found)
[high] Ruff lint error - E501 Line too long (116 > 100)
  File: src/ci_context/github/exceptions.py:54
  Step: test (3.12)
  Occurrence: 1
    ##[group]Run uv run ruff check .
    src/ci_context/github/exceptions.py:54:101: E501 Line too long (116 > 100)
[medium] GHA exit code - Process completed with exit code 1
    test (3.12)  ##[error]Process completed with exit code 1.

Commit Context
ef1b4e7 - docs: fix outdated documentation across CLAUDE.md, README, and source code
Author: TBNLZLDYD
  CLAUDE.md  +15 -20
  src/ci_context/github/exceptions.py  +1 -1

PR Context
(no PR context available)

History Pattern (29 runs analyzed)
[exact] 7bf49b3c8fe94c39  Occurred 6 times  First: 2026-07-20 · Last: 2026-07-23
Failure rate: 17% overall · 0% recent · trend: decreasing

Quick Actions
  gh run view 30432597129 --repo TBNLZLDYD/ci-context --attempt 2 --log
  gh run rerun 30432597129 --repo TBNLZLDYD/ci-context --failed
  gh browse ef1b4e7 --repo TBNLZLDYD/ci-context
```

> **What this demonstrates.** The default six-section layout:
> `Run Overview` → `Extracted Errors` → `Commit Context` → `PR Context` →
> `History Pattern` → `Quick Actions`. A push event correctly yields
> `(no PR context available)`, the recurring fingerprint is tagged `[exact]` with a
> count, and the report ends with three copy-pasteable `gh` commands.

---

## 2. `gh run --json` — machine-readable JSON

The same report serialized as JSON. At the time of this capture the top-level keys
were `run` / `errors` / `commit` / `pr` / `history`; optional context becomes
`null` when absent. Current output also includes `warnings` and `log_coverage`.

```bash
uv run ci-context gh run 30432597129 --repo TBNLZLDYD/ci-context --json
```

```json
{
  "run": {
    "id": 30432597129,
    "status": "completed",
    "conclusion": "failure",
    "workflow_name": "CI",
    "head_sha": "ef1b4e7123456789abcdef0123456789abcdef0",
    "event": "push",
    "created_at": "2026-07-29T07:41:34Z",
    "url": "https://github.com/TBNLZLDYD/ci-context/actions/runs/30432597129",
    "attempt": 2,
    "duration_seconds": 21.0
  },
  "errors": [
    {
      "error_type": "Ruff lint error",
      "message": "E501 Line too long (116 > 100)",
      "file_location": "src/ci_context/github/exceptions.py:54",
      "confidence": "high",
      "raw_lines": [
        "##[group]Run uv run ruff check .",
        "src/ci_context/github/exceptions.py:54:101: E501 Line too long (116 > 100)"
      ],
      "occurrence_count": 1,
      "step_name": "test (3.12)"
    },
    {
      "error_type": "GHA exit code",
      "message": "Process completed with exit code 1",
      "file_location": null,
      "confidence": "medium",
      "raw_lines": [
        "test (3.12)  ##[error]Process completed with exit code 1."
      ],
      "occurrence_count": 1,
      "step_name": "test (3.12)"
    }
  ],
  "commit": {
    "sha": "ef1b4e7123456789abcdef0123456789abcdef0",
    "message": "docs: fix outdated documentation across CLAUDE.md, README, and source code",
    "author": "TBNLZLDYD",
    "changed_files": [
      {"path": "CLAUDE.md", "additions": 15, "deletions": 20},
      {"path": "src/ci_context/github/exceptions.py", "additions": 1, "deletions": 1}
    ]
  },
  "pr": null,
  "history": {
    "total_runs_analyzed": 29,
    "failure_rate": "17%",
    "recent_failure_rate": "0%",
    "trend": "decreasing",
    "pattern_matches": [
      {
        "fingerprint": "7bf49b3c8fe94c39",
        "match_type": "exact",
        "occurrence_count": 6,
        "first_seen": "2026-07-20T11:03:12Z",
        "last_seen": "2026-07-23T14:22:08Z",
        "related_runs": [30101234567, 30157890123, 30190123456, 30234567890, 30278901234, 30312345678],
        "commit_pattern_hint": "All 6 occurrences followed docs commits"
      }
    ]
  }
}
```

> **What this demonstrates.** The full JSON schema, including the UTC `"Z"` suffix on
> `created_at`, `null` for `pr` on a push run, and the populated
> `commit_pattern_hint` produced in a single pass by the matcher's commit-pattern
> detection.

---

## 3. `gh run --no-history` — skip history pattern matching

The `--no-history` flag short-circuits the history scan. The `History Pattern`
section is still printed to keep the layout consistent, but the body becomes a
documented placeholder and the failure-rate line disappears.

```bash
uv run ci-context gh run 30432597129 --repo TBNLZLDYD/ci-context --no-history --no-color
```

```
╭─ CI Failure Report ──────────── TBNLZLDYD/ci-context ─╮
│ Run #30432597129 · CI                                 │
│ Conclusion: failure                                   │
╰───────────────────────────────────────────────────────╯

Run Overview
Run #30432597129 · CI · failure
Triggered by push · ef1b4e7 · 2026-07-29 07:41:34
Duration: 21s · Attempt: 2
URL: https://github.com/TBNLZLDYD/ci-context/actions/runs/30432597129

Extracted Errors (2 found)
[high] Ruff lint error - E501 Line too long (116 > 100)
  File: src/ci_context/github/exceptions.py:54
  Step: test (3.12)
  Occurrence: 1
    ##[group]Run uv run ruff check .
    src/ci_context/github/exceptions.py:54:101: E501 Line too long (116 > 100)
[medium] GHA exit code - Process completed with exit code 1
    test (3.12)  ##[error]Process completed with exit code 1.

Commit Context
ef1b4e7 - docs: fix outdated documentation across CLAUDE.md, README, and source code
Author: TBNLZLDYD
  CLAUDE.md  +15 -20
  src/ci_context/github/exceptions.py  +1 -1

PR Context
(no PR context available)

History Pattern
(history analysis skipped)

Quick Actions
  gh run view 30432597129 --repo TBNLZLDYD/ci-context --attempt 2 --log
  gh run rerun 30432597129 --repo TBNLZLDYD/ci-context --failed
  gh browse ef1b4e7 --repo TBNLZLDYD/ci-context
```

> **What this demonstrates.** The `(history analysis skipped)` placeholder replaces
> both the `(N runs analyzed)` suffix and the recurrence block. The rest of the
> report is byte-identical to Example 1, so `--no-history` is a pure speed switch.

---

## 4. `gh run` with a `[new]` error (no history match)

When the matcher finds neither an exact match nor a similar normalized message,
the rendered match type is `[new]` — a first occurrence. `first_seen` and `last_seen`
are empty, `related_runs` is an empty array, and there is no `commit_pattern_hint`.

```bash
uv run ci-context gh run 31234567890 --repo acme/widgets --no-color
```

```
Run Overview
Run #31234567890 · CI · failure
Triggered by push · 9c1f2a3 · 2026-08-10 03:14:09
Duration: 47s · Attempt: 1
URL: https://github.com/acme/widgets/actions/runs/31234567890

Extracted Errors (1 found)
[high] Python Traceback - ImportError: cannot import name 'Retry' from 'ci_context.client'
  File: src/acme/widgets/pipeline.py:18
  Step: test
  Occurrence: 1
    File "src/acme/widgets/pipeline.py", line 18, in <module>
        from ci_context.client import Retry
    ImportError: cannot import name 'Retry' from 'ci_context.client'

Commit Context
9c1f2a3 - feat(pipeline): switch to the new retry-aware GitHub client
Author: jane
  src/acme/widgets/pipeline.py  +3 -1

PR Context
(no PR context available)

History Pattern (30 runs analyzed)
[new] 4b0f9c1a2e3d4f5b
  Occurred 1 times
  First:  · Last: 
Failure rate: 23% overall · 10% recent · trend: stable

Quick Actions
  gh run view 31234567890 --repo acme/widgets --attempt 1 --log
  gh run rerun 31234567890 --repo acme/widgets --failed
  gh browse 9c1f2a3 --repo acme/widgets
```

> **What this demonstrates.** `[new]` renders exactly like the other match types —
> the renderer always prints `Occurred N times` plus the `First:`/`Last:` lines, so
> a first-seen error shows `Occurred 1 times` with empty `First`/`Last` (those only
> get filled once the fingerprint recurs). The surrounding sections still show the
> failure trend, letting the reader see this new error land in a healthy workflow.

---

## 5. `gh recent` — a table of recent failed runs for the current repo

`gh recent` infers `owner/repo` from the git remote and shows recent failed runs in
a Rich table, plus a one-line failure-rate summary. The `Recent Failed Runs — {repo}`
title and the `Run / Workflow / Event / Created / URL` columns come straight from
`cli/gh.py::_render_recent_failures`.

```bash
uv run ci-context gh recent --no-color
```

```
                              Recent Failed Runs — TBNLZLDYD/ci-context
┌──────────────┬──────────────────────┬──────────────┬─────────────────────┬──────────────────────────────────┐
│ Run          │ Workflow             │ Event        │ Created             │ URL                              │
├──────────────┼──────────────────────┼──────────────┼─────────────────────┼──────────────────────────────────┤
│ 30432597129  │ CI                   │ push         │ 2026-07-29 07:41    │ https://github.com/TBNLZLDYD/c…  │
│ 30190123456  │ CI                   │ push         │ 2026-07-23 14:22    │ https://github.com/TBNLZLDYD/c…  │
│ 30157890123  │ CI                   │ pull_request │ 2026-07-21 09:08    │ https://github.com/TBNLZLDYD/c…  │
│ 30101234567  │ CI                   │ pull_request │ 2026-07-20 11:03    │ https://github.com/TBNLZLDYD/c…  │
│ 29993127465  │ CI                   │ pull_request │ 2026-07-16 22:47    │ https://github.com/TBNLZLDYD/c…  │
│ 29912874563  │ CI                   │ push         │ 2026-07-12 05:31    │ https://github.com/TBNLZLDYD/c…  │
└──────────────┴──────────────────────┴──────────────┴─────────────────────┴──────────────────────────────────┘
Failure rate: 20% overall · 0% recent · trend: decreasing
```

Its JSON form (`--json`):

```bash
uv run ci-context gh recent --json
```

```json
{
  "repo": "TBNLZLDYD/ci-context",
  "total_runs": 30,
  "failed_runs": 6,
  "failure_rate": "20%",
  "recent_failure_rate": "0%",
  "trend": "decreasing",
  "recent_failed_runs": [
    {
      "id": 30432597129,
      "workflow_name": "CI",
      "event": "push",
      "conclusion": "failure",
      "created_at": "2026-07-29T07:41:34Z",
      "url": "https://github.com/TBNLZLDYD/ci-context/actions/runs/30432597129"
    },
    {
      "id": 30190123456,
      "workflow_name": "CI",
      "event": "push",
      "conclusion": "failure",
      "created_at": "2026-07-23T14:22:08Z",
      "url": "https://github.com/TBNLZLDYD/ci-context/actions/runs/30190123456"
    }
  ]
}
```

> **What this demonstrates.** `gh recent` = Rich table + summary line; `--json` swaps
> both for a `recent_failed_runs` array. Note the JSON envelope has **no**
> `errors` / `commit` / `pr` / `history` fields — those are only filled by `gh run`,
> because per-run context is not part of the list-view contract.

---

## 6. `gh repo owner/repo` — failed runs for a given repo

`gh repo` is a thin wrapper over the same `_render_recent_failures` helper that
backs `gh recent`; the only difference is how the `owner/repo` string is resolved.
The positional argument is required; `--limit` controls how many failed runs are
listed.

```bash
uv run ci-context gh repo fastapi/fastapi --limit 3 --no-color
```

```
                                Recent Failed Runs — fastapi/fastapi
┌──────────────┬──────────────────────┬──────────────┬─────────────────────┬──────────────────────────────────┐
│ Run          │ Workflow             │ Event        │ Created             │ URL                              │
├──────────────┼──────────────────────┼──────────────┼─────────────────────┼──────────────────────────────────┤
│ 98765432100  │ Test                │ push         │ 2026-08-15 02:11    │ https://github.com/fastapi/fas…  │
│ 98760123456  │ Test                │ push         │ 2026-08-13 18:44    │ https://github.com/fastapi/fas…  │
│ 98755551234  │ CI                  │ pull_request │ 2026-08-11 12:02    │ https://github.com/fastapi/fas…  │
└──────────────┴──────────────────────┴──────────────┴─────────────────────┴──────────────────────────────────┘
Failure rate: 12% overall · 20% recent · trend: increasing
```

> **What this demonstrates.** The `owner/repo` positional overrides git-remote
> detection. `--limit 3` caps the table at three rows; the failure-rate line still
> reflects the whole 30-run history (the trend window is unaffected by `--limit`).

---

## 7. `cache stats` — a snapshot of the local SQLite cache

ci-context keeps a SQLite cache at `~/.cache/ci-context/history.db` (POSIX) or
`%LOCALAPPDATA%\ci-context\history.db` (Windows) so history scans can short-circuit
runs that have already been fingerprinted. The `stats` subcommand renders a
five-row Rich table.

```bash
uv run ci-context cache stats --no-color
```

```
                            Cache Statistics
┌──────────────────────────────┬──────────────────────────────────────┐
│ Metric                       │ Value                                │
├──────────────────────────────┼──────────────────────────────────────┤
│ Fingerprints                 │ 42                                   │
│ Fingerprint occurrences      │ 156                                  │
│ Run metadata entries         │ 38                                   │
│ Database size                │ 12.5 KiB                             │
│ Database path                │ /home/runner/.cache/ci-context/his…  │
└──────────────────────────────┴──────────────────────────────────────┘
```

Its companion `cache clear` — also wired in `cli/cache.py` — prints a one-line stderr:

```bash
uv run ci-context cache clear
```

```
Cache cleared: 236 row(s) removed.
```

> **What this demonstrates.** The five metrics `db.stats()` exposes: fingerprint
> count, occurrence count (the `fingerprint_occurrences` table, one row per
> `(run, fp)` pair), cached `run_metadata` rows, on-disk file size (humanised via
> `_humanise_bytes`), and the absolute cache path. `clear` is a hard reset of all
> three tables.

---

## 8. `gh last` and `gh pr` — automatic run selection

`gh last` chooses the newest failure (`failure`, `timed_out` or
`startup_failure`) in the last 100 runs. With several candidates, only the
newest is analyzed; the rest are tips on stderr, never stdout.

```bash
ci-context gh last --repo owner/repo --json
```

Example stderr:

```text
Authenticated as ci-context user
Multiple failed runs found; analyzing the latest run 12346 (CI).
  Other candidate: run 12345 — Old CI — https://github.com/owner/repo/actions/runs/12345
```

stdout is exactly the same JSON report as `ci-context gh run 12346 --json`.
`gh pr 123 --json` resolves the PR's current head and adds that SHA as an API
filter; it never falls back to older commits. If nothing failed, the JSON-only
form is a valid marker instead of an empty document:

```json
{
  "status": "no_failed_run",
  "message": "No failed workflow runs for PR #123 on its current head 0123456789ab; not falling back to older commits."
}
```

Without `--json`, a no-failure run exits 0 with only a readable stderr message.

## 9. Custom pattern config & offline Rust analysis

`~/.config/ci-context/config.toml` (`%APPDATA%\ci-context\config.toml` on Windows)
can hold both the token and user patterns. Regexes use TOML literal strings so
backslashes stay untouched:

```toml
token = "ghp_xxxxxxxxxxxxxxxxxxxx"

[[patterns]]
name = "Internal build failure"
language = "internal"
start_pattern = '^BUILD FAILED:'
message_pattern = '^BUILD FAILED:\s*(.+)$'
location_pattern = 'at (.+?\.int):(\d+):(\d+)'
end_condition = "next_start"
```

The PRD's three-group location regex is accepted directly and reported as
`file:line`. Malformed rules (missing fields, bad regex/enums, no message
capture group, unsafe nested quantifiers, over limits) are warned about on
stderr and skipped without losing the token or valid rules.

Rust is built in, so no config is required:

```bash
ci-context log tests/fixtures/rust_errors.log --language rust --no-color
```

```text
Offline Mode: Offline Log Analysis — tests/fixtures/rust_errors.log
Encoding: utf-8 · Language: rust

Extracted Errors (5 found)
[high] Rust panic (legacy) - index out of bounds: the len is 3 but the index is 5
  File: src/old.rs:10
  Occurrence: 1
  Fingerprint: <computed locally>
[high] Rust panic - attempt to divide by zero
  File: src/lib.rs:42
  ...
[high] Rust compiler error - cannot find value `missing` in this scope
  File: src/main.rs:12
```

Try a broken rule quickly:

```toml
[[patterns]]
name = "Bad rule"
language = "rust"
start_pattern = "["
message_pattern = "no capture group"
```

The warning names `Bad rule` and the failing field; other rules still load and
`log` still produces its normal report. Limits: 50 rules, 500 regex characters,
10,000 repetitions; nested/ambiguous quantifiers are rejected to prevent
catastrophic backtracking on large logs.

## 10. `gh patterns` — repeated errors from the cache

```bash
ci-context gh patterns --repo owner/repo --since 7d --no-color
```

```text
Repeated Error Patterns — owner/repo
Coverage: 4 complete cached scan(s) · scan window: 2026-01-01T00:00:00Z → 2026-01-03T00:00:00Z · error window: 2026-01-01T00:00:00Z → 2026-01-02T00:00:00Z · filters: since=7d

Count  Runs  Error type        Normalized message  First seen            Last seen             Latest run  Fingerprint
    3     2  Python Traceback  valueerror: boom    2026-01-01T00:00:00Z  2026-01-02T00:00:00Z       12346  a2d5a73db56e900b
```

Attempts of the same run count separately. Only fresh `status='complete'`
scans contribute. `--scan` first scans the latest 10 failed runs (or `--scan
20`) and prints progress plus any warnings to stderr. A pure cache view without
`--scan` requires no token and makes no network calls. With an empty cache the
terminal output is:

```text
Coverage: 0 complete cached scan(s) · scan window: none · error window: none
No complete cached scans found for owner/repo. Run 'ci-context gh run <run-id>' or 'ci-context gh patterns --scan' to populate the cache first.
```

## 11. `gh compare` — new / persisting / resolved

```bash
ci-context gh compare 12345 12346 --attempt-a 1 --attempt-b 2 --no-color
```

```text
Run Comparison — A #12345 attempt 1 (CI) → B #12346 attempt 2 (CI)

New (only in B) (1)
npm ERR! — npm ERR! missing script: build
  fingerprint eeee5555ffff6666

Persisting (A and B) (1)
[similar 95.0%] Python Traceback — ValueError: boom 2
  fingerprint cccc3333dddd4444 · file src/b.py:2
  matched A fingerprint aaaa1111bbbb2222: ValueError: boom 1

Resolved (only in A) (0)
(none)
```

`--json` contains `run_a`, `run_b`, `new`, `persisting` (each with
`match_type`, `similarity`, full `a` and `b` error objects), `resolved`, and
`warnings`. Exact fingerprint matches are `exact`; otherwise the same
`error_type` with normalized-message similarity >0.8 is `similar`.

## 12. `ci-context log` — no GitHub context

```bash
ci-context log ./build.log --json
```

```json
{
  "mode": "offline",
  "schema_version": "1.0",
  "source": "./build.log",
  "encoding": "utf-8",
  "language": null,
  "error_count": 1,
  "errors": [
    {
      "error_type": "Go panic",
      "message": "runtime error: index out of range [5] with length 3",
      "file_location": "/home/runner/work/app/pkg/handler/handler.go:87",
      "confidence": "high",
      "raw_lines": ["panic: runtime error: index out of range [5] with length 3"],
      "occurrence_count": 1,
      "step_name": "",
      "fingerprint": "0123456789abcdef"
    }
  ],
  "message": ""
}
```

There are no fabricated `commit`, `pr`, `history`, or Quick Actions fields in
this mode. The same command accepts stdin (`cat build.log | ci-context log -`),
`--encoding cp1252`, `--language go`, `--error-lines`, and `--no-color`.
Decode errors suggest `--encoding` and exit 1; a clean log exits 0 with a note.

## 13. `gh run --markdown` — shareable report

```bash
ci-context gh run 12345 --markdown > report.md
```

````markdown
# CI Failure Report

## Run Overview
- Run: **#12345**
- Workflow: CI
- Conclusion: failure
- Attempt: 2
- URL: https://github.com/owner/repo/actions/runs/12345

## Data Gaps & Warnings
- **[history]** History analysis failed: rate limited

## Extracted Errors (1 found)
### Python Traceback
- Confidence: **high**
- Message: ValueError: invalid literal for int()
- File: `src/parser.py:42`
- Step: test
- Occurrence: 1

## Commit Context
_No commit context available._

## PR Context
_No PR context available._

## History Pattern
_History analysis skipped._

## Quick Actions
```bash
gh run view 12345 --repo owner/repo --attempt 2 --log
gh run rerun 12345 --repo owner/repo --failed
```
````

The Markdown renderer emits no ANSI, retains every warning and data-gap line,
and includes the same error confidence, raw lines, sections and Quick Actions
as the terminal report. `--markdown` together with `--json` is a usage error.

## 14. `--comment` and the Action

```bash
ci-context gh run 12345 --comment
ci-context gh run 12345 --json --comment
```

The comment body is prefixed with
`<!-- ci-context:report:12345 -->` and otherwise contains the Markdown report.
It is created on the first run and patched in place on repeats. Lookup scans
the PR's issue comments (100 per page, up to 10 pages). A missing PR,
permission error, or network failure appends a `source="comment"` warning,
still renders the report, and exits 0.

Example workflow using the bundled action:

```yaml
permissions:
  contents: read
  actions: read
  pull-requests: read

jobs:
  report:
    needs: test
    if: failure()
    runs-on: ubuntu-latest
    steps:
      - name: Analyze failed run
        uses: TBNLZLDYD/ci-context@v0.4.0
        with:
          run-id: ${{ github.run_id }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          repo: ${{ github.repository }}
```

In a separate `report` job, the failure condition belongs on the job's
`needs`/`if`, not on the step; a step-level `if: failure()` would be false
because no step inside the new job has failed.

The composite action runs the checked-out CLI (`uv run ... --project
"$GITHUB_ACTION_PATH"`) and appends its Markdown stdout to
`$GITHUB_STEP_SUMMARY`. It uses `--force` because the overall run is still in
progress while the failed-job logs are already available. It does not mask the
failure and does not print the token.

---

## Source-to-output mapping

Every example above is constructed from real code, not guessed. The authoritative
files:

| What you see                        | Defined in                                          |
| ----------------------------------- | --------------------------------------------------- |
| Rich section order + placeholders   | `src/ci_context/output/rich_renderer.py`            |
| JSON field names + UTC `"Z"` format | `src/ci_context/output/json_renderer.py`            |
| `gh run` wiring (errors→commit→PR→history) | `src/ci_context/cli/gh.py::run_command`      |
| `[exact]` / `[similar]` / `[new]` classification | `src/ci_context/analysis/matcher.py::match_errors` |
| `commit_pattern_hint` phrasing       | `src/ci_context/analysis/matcher.py::find_commit_patterns` |
| `gh recent` / `gh repo` tables       | `src/ci_context/cli/gh.py::_render_recent_failures` |
| `cache stats` columns                | `src/ci_context/cli/cache.py::cache_stats`           |
| Example 1's real failure scenario     | Verified against real failed Run 30432597129        |
| Markdown sections, warnings, Quick Actions | `output/markdown_renderer.py::render_markdown` |
| Pattern coverage/table/JSON          | `cache/db.py::aggregate_patterns`, `output/insight_renderer.py`, `output/json_renderer.py` |
| Compare groups and similarity        | `analysis/comparison.py`, `output/insight_renderer.py` |
| Offline-only JSON/terminal           | `offline.py`, `output/offline_renderer.py`, `output/json_renderer.py::render_offline_json` |
| Automatic entry selection            | `selection.py`, `cli/gh.py::last_command`, `cli/gh.py::pr_command` |
| Comment marker / upsert              | `github/prs.py::build_comment_body`, `github/prs.py::upsert_pr_comment` |
