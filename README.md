# ci-context

[![CI](https://github.com/TBNLZLDYD/ci-context/actions/workflows/ci.yml/badge.svg)](https://github.com/TBNLZLDYD/ci-context/actions/workflows/ci.yml)
[![GitHub Marketplace](https://img.shields.io/badge/Marketplace-ci--context%20Failure%20Report-2F81F7)](https://github.com/marketplace/actions/ci-context-failure-report)
[![PyPI version](https://img.shields.io/pypi/v/ci-context)](https://pypi.org/project/ci-context/)
[![PyPI downloads](https://img.shields.io/pepy/dm/ci-context)](https://pepy.tech/project/ci-context)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/pypi/pyversions/ci-context)](https://pypi.org/project/ci-context/)

> One command to get full CI failure context.

![One failed run ID in, a six-section report out.](assets/ci-context-marketing.gif)

**ci-context** is a Python CLI for debugging GitHub Actions. Given a
failed run ID, it pulls the run's logs, triggering commit, PR reviews,
and the recent history of the same workflow, then synthesises all of
it into a single readable failure-diagnosis report. It answers the
question every CI debugging session starts with — *"why did my GitHub
Actions run fail?"* — without the 10-30 minutes of manually digging
through logs, commits, and PR comments.

The pipeline is **deterministic, zero-AI, local-first**: a regex-based
error extractor, a stable fingerprint matcher, and a SQLite cache keep
every run fast and auditable. Errors are classified against the last N
runs of the same workflow as `[exact]`, `[similar]`, or `[new]`, so a
recurring error across runs is easy to spot at a glance instead of
re-reading the same stack trace every Monday. In short: a single
command that turns a failed run ID into the failures context you
already wanted — for one-off triage, for post-mortems, and for
debugging CI in general.

Version 0.4.0 extends that same deterministic pipeline with automatic entry
points (`gh last`, `gh pr`), cross-run trends and comparisons (`gh patterns`,
`gh compare`), fully offline local-log analysis (`log`), shareable reports
(`--markdown`, PR comments, GitHub Action / Step Summary), and extensible
error patterns with built-in Rust, C#, Ruby and PHP support.

## Add it to your workflow (no install)

The fastest way to use ci-context is the bundled composite Action: no Python
install, no PyPI step, read-only permissions, and the report lands in the
failed run's **Step Summary**. It is listed on the
[GitHub Marketplace](https://github.com/marketplace/actions/ci-context-failure-report).
Put it in a separate `report` job that depends on your failing job:

```yaml
on: [push, pull_request]

permissions:
  contents: read
  actions: read
  pull-requests: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pytest -q              # your existing test command

  report:
    needs: test
    if: failure()
    runs-on: ubuntu-latest
    steps:
      - name: Analyze failed run
        uses: TBNLZLDYD/ci-context@v0.4.1
        with:
          run-id: ${{ github.run_id }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          repo: ${{ github.repository }}
```

When `test` fails, the `report` job appends the six-section Markdown report
(Run Overview, Extracted Errors, Commit Context, PR Context, History Pattern,
Quick Actions) to the run's Step Summary. The job-level `if: failure()` is
required — do not repeat it on the action step, because no earlier step in the
new job has failed and the step would be skipped. The original failure is
never masked, and the Action runs `ci-context` from its own checkout, so the
action ref and CLI version always match. See
[`examples/ci-context-report.yml`](examples/ci-context-report.yml) for the
complete example; the rest of this README covers the CLI.

## Quick Start

```bash
# 1. Install (requires Python 3.11+)
pip install ci-context
# or, for an isolated environment:
pipx install ci-context

# 2. Make sure `gh auth login` has been run, or pass --token,
#    or write a config file (see Authentication below).

# 3. Analyse a failed run
ci-context gh run 12345 --repo owner/repo

# 4. From inside a git repo with a GitHub remote, the --repo flag is optional
cd your-repo
ci-context gh run 12345
```

That's the whole loop — one command turns a run ID into a six-section report
covering Run Overview, Extracted Errors, Commit Context, PR Context, History
Pattern, and Quick Actions. When context could not be fetched completely, a
Data Gaps & Warnings section appears near the top instead of being omitted
silently.

## Features

- **Authentication** — `--token` flag, config file, or `gh auth login`
  (auto-detected in that priority order).
- **Error extraction** — regex-based, tail-first scan, deduplicates
  across failed jobs, tags each error with a confidence level (high / medium
  / low) and the originating step. Capped at 10 per run. If any failed-job
  log cannot be read, the report lists the missing jobs and the reason.
- **Commit context** — triggering SHA, message, author, file list with
  `+/-` counts.
- **PR context** — title, number, author, state, review verdicts, latest
  review comment, and a body snippet (JSON output only; only when the run is
  `pull_request*` triggered).
- **History pattern matching** — classifies every error as `[exact]`,
  `[similar]`, or `[new]` against the last N runs of the same workflow;
  `[similar]` compares normalized messages within the same error type, not
  hash digests. Also shows a failure-rate trend and an optional
  commit-pattern hint.
- **Fingerprint cache** — recurring-run analysis short-circuits against a
  7-day SQLite cache (`~/.cache/ci-context/history.db`). Only complete scans
  count as cache hits; partially read runs are retried, and the cache key
  includes the workflow attempt.
- **Data-gap warnings** — partial job-log coverage and failed PR, commit or
  history lookups are reported in the terminal and in JSON instead of being
  turned into “no data”.
- **Reliability** — automatic retry with exponential backoff, rate-limit
  pre-check with friendly error, 10 s network timeout, large-log
  truncation (head + tail windows with a `... (skipped N lines) ...` marker).
- **Two output formats** — Rich-coloured terminal report (default) and
  machine-readable JSON via `--json`.
- **One-command entry points** — `gh last` selects the newest failed run in
  the repository; `gh pr <n>` selects the newest failed run on that PR's
  current head and never falls back to an older commit.
- **Trends and comparison** — `gh patterns` aggregates complete cached scans
  by fingerprint (no network unless `--scan` is passed), and `gh compare`
  classifies errors as new, exact/similar persistent, or resolved.
- **Offline analysis** — `log <path>` (or `-` for stdin) runs the same
  normalizer and extractor with no token, network access, or GitHub cache.
  It reports only offline data and includes each error's fingerprint.
- **Shareable reports** — `--markdown` on `gh run`, an idempotent `--comment`
  upsert on the associated PR, and the bundled composite Action that writes
  the Markdown report to `$GITHUB_STEP_SUMMARY`.
- **Extensible patterns** — `[[patterns]]` in `config.toml` adds or overrides
  regex rules; Rust, C#, Ruby and PHP are built in. Invalid rules are skipped
  with warnings, and unsafe regex shapes are rejected with bounded inputs.
- **Run metadata cache** — completed run snapshots are cached per
  `(run_id, repo, attempt)`, so a repeated `gh run` can avoid the metadata
  API call within the 7-day TTL.

## Commands

### `ci-context gh run <run-id>`

Analyse a single GitHub Actions run and print a failure report.

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--repo` | `-r` | auto-detected from `git remote` | Repository in `owner/repo` format. |
| `--attempt` | | latest | Attempt number to analyse. Its own conclusion and metadata are used. |
| `--force` | | `false` | Analyse non-failure runs (success, in-progress, cancelled, etc.). |
| `--no-history` | | `false` | Skip history pattern matching. |
| `--no-pr` | | `false` | Skip PR context fetching. |
| `--max-history` | | `30` | Number of historical runs to scan. |
| `--error-lines` | | `5` | Raw log lines to show per error (capped at 5 — the extractor never keeps more). |
| `--json` | `-j` | `false` | Emit JSON conforming to the F6 schema. |
| `--markdown` | | `false` | Emit the full report as plain Markdown (mutually exclusive with `--json`). |
| `--comment` | | `false` | Create or update this run's Markdown report comment on its PR. |
| `--no-color` | | `false` | Strip ANSI colour codes. |
| `--token` | | from config / `gh auth` | GitHub API token. |

```bash
# Standard usage
ci-context gh run 12345 --repo owner/repo

# JSON for piping into jq
ci-context gh run 12345 --repo owner/repo --json | jq '.errors'

# Skip slow context fetches
ci-context gh run 12345 --no-history --no-pr

# Inspect an in-progress run
ci-context gh run 12345 --force

# Shareable Markdown (no ANSI) and an idempotent PR comment
ci-context gh run 12345 --markdown > report.md
ci-context gh run 12345 --comment

# JSON stdout, Markdown comment
ci-context gh run 12345 --json --comment
```

`--markdown` and `--json` together are a CLI usage error (exit code 2).
`--comment` is independent of stdout: the comment always contains the
Markdown report, even with `--json`. It needs a token with
`pull-requests: write` (for classic tokens, the `repo` scope). If the run has
no associated PR, or the comment API is denied/unavailable, the command adds a
warning on stderr, still prints the report, and exits 0 because the report
itself succeeded. A per-run hidden marker makes repeated invocations update
the existing comment instead of posting duplicates.

### `ci-context gh last`

Analyse the newest failed run (`failure`, `timed_out` or `startup_failure`) in
the repository, looking at up to the 100 most recent runs. This is equivalent
to finding the run and then invoking `gh run <id>`.

| Option | Default | Description |
|--------|---------|-------------|
| `--repo` / `-r` | auto-detected | Repository in `owner/repo` format. |
| `--workflow` | all workflows | Only consider runs of this workflow file (e.g. `ci.yml`). |
| `--no-history`, `--no-pr`, `--max-history` | same as `gh run` | Analysis context controls. |
| `--error-lines`, `--json`, `--markdown`, `--no-color`, `--force`, `--token` | same as `gh run` | Output/auth controls. |

When several failures are candidates, the newest is analysed and the others
(run ID, workflow name, URL) are listed on stderr. No interactive selection is
performed. If no failure exists in the window, the command prints a clear
message and exits 0; with `--json`, stdout is a valid
`{"status": "no_failed_run", "message": "..."}` object.

### `ci-context gh pr <number>`

Resolve the PR's current head SHA and analyse the newest failed run on that
exact head. Supports the same options as `gh last` plus `--workflow` to filter
candidates. If that head has no failed run, ci-context reports this and exits
0 — it never falls back to an older commit. A missing PR, authentication
failure, rate limit, or network error exits 1.

```bash
ci-context gh pr 123
ci-context gh pr 123 --workflow ci.yml --no-history
ci-context gh pr 123 --json
```

### `ci-context gh patterns`

Aggregate repeated errors across complete cached scans. Without `--scan` this
is a **read-only cache view**: it makes no network requests and resolves no
token. The output always discloses coverage (complete cached scan count, scan
window, and matching error window), and an empty result explains why instead
of claiming there are no recurring errors.

```bash
ci-context gh patterns
ci-context gh patterns --since 7d --json
ci-context gh patterns --scan                 # scan latest 10 failed runs first
ci-context gh patterns --scan 20 --workflow ci.yml --since 14d
```

`--scan [N]` (N defaults to 10, max 100) actively scans the latest up-to-N
failed runs through the same bounded history pipeline, reusing fresh complete
scans and writing new ones to the cache. Progress and per-run warnings go to
stderr. Partial scans (a failed job log could not be read) are stored as
`partial`, are never aggregated as complete, and are retried next time.

Each row shows error type and normalized message, occurrence count (one per
`(run_id, attempt)` for a fingerprint, so attempts are counted separately),
distinct run count, first/last occurrence time, latest run ID, and fingerprint.
Rows sort by occurrence count descending, then most recent occurrence.
`--since` accepts a day window such as `7d` or `14d`; cache TTL still applies
to the underlying scan records.

### `ci-context gh compare <runA> <runB>`

Fetch and extract errors from two runs and group them into **New** (only B),
**Persisting** (A and B), and **Resolved** (only A). Exact fingerprint matches
are `exact`; an unmatched pair with the same `error_type` and a normalized
message similarity above 0.8 is `similar`. Defaults compare each run's latest
attempt; `--attempt-a` / `--attempt-b` pin specific attempts. Results can use
the cache or live extraction; this implementation re-extracts the requested
attempts and writes complete/partial scan records back to the cache.

```bash
ci-context gh compare 12345 12346
ci-context gh compare 12345 12346 --attempt-a 1 --attempt-b 2 --json
```

Both `gh patterns` and `gh compare` accept `--repo`, `--token`, `--json`, and
`--no-color`; stdout stays renderer-only, with progress and warnings on
stderr.

### `ci-context gh recent`

Show recent failed runs for the repository resolved from `--repo` or the
current git remote. Lists the most recent failed runs and prints the
overall / recent failure rate plus a trend (`increasing` / `stable` /
`decreasing`). Rates only count completed runs with a clear success/failure
outcome; queued, in-progress, cancelled, skipped, neutral, stale and
action-required runs are excluded.

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--repo` | `-r` | auto-detected from `git remote` | Repository in `owner/repo` format. |
| `--limit` | | `10` | Number of recent failed runs to display. |
| `--json` | `-j` | `false` | Emit JSON. |
| `--no-color` | | `false` | Strip ANSI colour codes. |
| `--token` | | from config / `gh auth` | GitHub API token. |

```bash
ci-context gh recent
ci-context gh recent --repo owner/repo --limit 20
```

### `ci-context gh repo <owner/repo>`

Show recent failed runs for an explicit repository. Same output as `gh
recent` but takes the repo as a positional argument instead of inferring
it from the working directory.

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--limit` | | `10` | Number of recent failed runs to display. |
| `--json` | `-j` | `false` | Emit JSON. |
| `--no-color` | | `false` | Strip ANSI colour codes. |
| `--token` | | from config / `gh auth` | GitHub API token. |

```bash
ci-context gh repo owner/repo
ci-context gh repo owner/repo --limit 25 --json
```

### `ci-context log <path>`

Analyse a local log file with the same normalizer and extractor used for
GitHub Actions logs. `<path>` may be `-` to read stdin. This command is
**completely offline**: it makes no network requests, needs no token, and
does not read or write the GitHub cache. Fingerprints are computed locally
and included in the output; commit/PR/history/Quick Actions sections are not
shown or fabricated.

| Option | Default | Description |
|--------|---------|-------------|
| `--json` / `-j` | `false` | Offline-only JSON (`mode: "offline"`, errors plus fingerprints). |
| `--encoding` | `utf-8` | Input encoding; UTF-8 BOM is stripped automatically. |
| `--language` | all registered | Restrict extraction, e.g. `python`, `node`, `go`, `rust`, `csharp`, `ruby`, `php`. |
| `--error-lines` | `5` | Raw log lines per error (capped at 5). |
| `--no-color` | `false` | Strip ANSI colour codes from terminal output. |

```bash
ci-context log ./build.log
ci-context log ./build.log --language rust --json
cat build.log | ci-context log -
ci-context log ./latin1.log --encoding cp1252
```

Decode failures, unknown encodings/languages, and unreadable files exit 1 with
an actionable message (no traceback). A successfully analyzed log with no
recognized error exits 0 and says so. Logs over 2000 lines (or 10 MB) use the
same head+tail window and skipped-line marker as remote job logs.

### Markdown reports, PR comments, and the GitHub Action

`gh run --markdown` renders all report sections, warnings, confidence levels
and Quick Actions as ANSI-free Markdown. The same renderer backs `--comment`.
The bundled [composite Action](action.yml) can run automatically when a job
fails and append the report to the job's Step Summary; see
[the example workflow](examples/ci-context-report.yml).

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
        uses: TBNLZLDYD/ci-context@v0.4.1
        with:
          run-id: ${{ github.run_id }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          repo: ${{ github.repository }}
```

Do not repeat `if: failure()` on the action step in this separate `report`
job: the failure condition belongs on the job (via `needs`), and inside the
new job no earlier step has failed. A step-level condition would skip the
report. The same step-level condition is correct only when the action runs in
the same job after failing commands.

The Action installs `uv`, runs the checked-out CLI from `GITHUB_ACTION_PATH`,
writes only to `$GITHUB_STEP_SUMMARY`, and therefore does not require a PyPI
release or permissions beyond reading actions/contents/PRs. It never masks the
original failed workflow and fails itself if report generation fails. For a
PR comment, run `ci-context gh run <id> --comment` with a token that has
`pull-requests: write`; never pass a token through untrusted arguments or print
it in logs. The Action itself does not post comments.

### `ci-context cache …`

Manage the local fingerprint / run-metadata cache.

| Command | Description |
|---------|-------------|
| `cache clear` | Empty every cache table. |
| `cache stats` | Show row counts, database size, and database path. |
| `cache purge` | Delete only TTL-expired rows (older than 7 days). |

```bash
ci-context cache stats
ci-context cache purge
ci-context cache clear
```

### Global options

| Option | Short | Description |
|--------|-------|-------------|
| `--version` | | Print version and exit. |
| `--verbose` | `-v` | Enable `DEBUG`-level logging (also surfaces stack traces on errors). |
| `--help` | `-h` | Show help for any command. |

## Authentication

Tokens are resolved in this priority order — the first one found wins.

1. **`--token` flag** — `ci-context gh run 12345 --token ghp_xxx`.
2. **Config file** at one of:
   - Linux / macOS: `$XDG_CONFIG_HOME/ci-context/config.toml` or
     `~/.config/ci-context/config.toml`
   - Windows: `%APPDATA%\ci-context\config.toml`

   File format (TOML):

   ```toml
   token = "ghp_xxxxxxxxxxxxxxxxxxxx"
   ```

3. **`gh auth token`** — invokes the GitHub CLI's own token. Requires
   `gh` to be installed and authenticated.

If none of these yield a token, the command exits with an `AuthError`
that lists every method it tried.

## Custom error patterns

The same `config.toml` can define user patterns under `[[patterns]]`. Existing
token-only configurations keep working. User patterns are merged with the
built-ins: same `language` + same `name` replaces the built-in rule; all other
rules are appended. Rust, C#, Ruby and PHP are built in; `log --language` and
automatic extraction use them without configuration.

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

Use TOML **single-quoted literal strings** (as above) for regexes so
backslashes such as `\s` and `\d` are not interpreted as TOML escapes. Use
double-quoted strings only when you intentionally escape every backslash
(`"\\d+"`). `message_pattern` must contain at least one capturing group.
The PRD's three-group `location_pattern` form (file, line, column) is accepted
and normalized to `file:line` in reports; 0, 1 or 2 groups are also supported.

Supported fields: `name`, `language`, `start_pattern`, `message_pattern`,
optional `location_pattern`, `end_condition` (`blank_line`, `next_start`,
`eof`, `fixed_lines`; default `next_start`), `block_size` (default 1, used by
`fixed_lines`), `end_pattern`, `context_pattern`, and `location_select`
(`first`/`last`, default `first`).

Validation is per rule and non-fatal: missing/invalid fields, invalid regexes,
bad enums, a `message_pattern` without a capturing group, over-limit rules, or
unsafe regex shapes produce a warning naming the rule and field, then that
rule is skipped while the token and other rules still work. Resource limits:
at most 50 user rules, 500 characters per regex, and 10,000 repetitions per
bounded quantifier. Nested/ambiguous quantifiers such as `(a+)+` or
`(a|aa)+` are rejected at load time to avoid catastrophic backtracking on
large logs; keep user regexes anchored and specific. See
[EXAMPLES.md](EXAMPLES.md#9-custom-pattern-config--offline-rust-analysis) for
a complete walkthrough.

## Report Structure

`ci-context gh run <id>` assembles a `FailureReport` and renders it as six
sections (terminal) or as one JSON object (`--json`).

| # | Section | Contents |
|---|---------|----------|
| 1 | **Run Overview** | Run ID, workflow, conclusion, trigger event, head SHA, duration, attempt, URL. |
| 2 | **Extracted Errors** | Up to 10 errors with type, message, file location, confidence, originating step, and a few raw log lines for context. |
| 3 | **Commit Context** | Triggering commit's message, author, timestamp, files changed with `+/-` counts, and a warning marker when dependencies change. |
| 4 | **PR Context** | Number, title, author, state, review verdicts, latest review comment, body snippet (JSON only). Only present for `pull_request` / `pull_request_target` runs. |
| 5 | **History Pattern** | Per-error `[exact]` / `[similar]` / `[new]` classification across the last N runs, plus overall vs. recent failure rate and trend. |
| 6 | **Quick Actions** | Ready-to-paste `gh` / `git` commands: view full log, view commit, view PR, re-run failed jobs. |

Use `--no-pr` and `--no-history` to skip the slower sections on demand.
Use `--max-history` to widen or narrow the history window.

When something is missing, the terminal report adds a **Data Gaps & Warnings**
section after Run Overview. `--json` exposes the same information as
`warnings` (`source`, `message`) and `log_coverage` (`total_jobs`,
`fetched_jobs`, `failed_job_ids`). Run and history records also include
`run.workflow_path`, `history.eligible_runs`, and
`history.recent_eligible_runs`.

`--attempt N` fetches that attempt's own run metadata and conclusion; it never
falls back to the latest attempt. Invalid attempts fail with an explicit error.

## Requirements

- **Python 3.11+** (uses `tomllib`, `match` statements, and modern typing).
- For GitHub commands (`gh ...`), a **GitHub API token** with access to the
  target repository — via any of the three authentication methods above —
  and network access to `api.github.com`. `gh patterns` without `--scan` and
  `ci-context log` need neither.

Networking note: for the lifetime of a `GitHubClient`, environment proxy
variables and the Windows registry proxy lookup are suppressed. Do not create
multiple `GitHubClient` instances in one process at the same time; closing one
would restore the process-wide proxy lookup for the others.

## Installation

### From PyPI

```bash
pip install ci-context
# or, recommended for an isolated environment:
pipx install ci-context
```

### From source (development)

The project uses **uv** for dependency management.

```bash
git clone https://github.com/TBNLZLDYD/ci-context
cd ci-context
uv sync --dev
uv run ci-context --version
```

Run the test suite:

```bash
uv run pytest
```

## Data & Cache Locations

| Resource | Linux / macOS | Windows |
|----------|---------------|---------|
| Cache DB | `~/.cache/ci-context/history.db` (`$XDG_CACHE_HOME` honoured) | `%LOCALAPPDATA%\ci-context\history.db` |
| Config file | `~/.config/ci-context/config.toml` (`$XDG_CONFIG_HOME` honoured) | `%APPDATA%\ci-context\config.toml` |
| Cache TTL | 7 days (lazy expiry) | 7 days (lazy expiry) |

The cache stores error fingerprints, per-attempt scan records (whether the scan
was complete, plus failed job ids), and run metadata keyed by
`(run_id, repo, attempt)` — never raw logs or tokens. Completed run snapshots
are reused within the 7-day TTL; an in-progress run is not cached. A cache
schema upgrade drops old cache tables and rebuilds them.

## Roadmap

The PRD's 0.2.0–0.4.0 scope (automatic entry points, trends/comparison,
offline logs, sharing/Action, custom patterns and four new languages) is
implemented in 0.4.0. Further direction is decided by real user issues, not by
an internal roadmap. Bug reports and feature requests filed against this
repository tell us what to build next — file an issue using the
[bug report](https://github.com/TBNLZLDYD/ci-context/issues/new?template=bug_report.yml)
or [feature request](https://github.com/TBNLZLDYD/ci-context/issues/new?template=feature_request.yml)
template and it will land in the next planning pass.

## License

MIT
