# AGENTS.md

This file provides guidance to coding agents (Kimi Code, Claude Code, etc.) when working with code in this repository.

## Project Overview

**ci-context** is a Python CLI tool that, given a failed GitHub Actions run ID, fetches and synthesizes all relevant context (errors, commit diff, PR reviews, history patterns) into a single readable report. Deterministic, zero AI dependency, local-first.

## Current Status: 0.4.1

The PRD's 0.2.0–0.4.0 scope is implemented and wired: automatic run selection,
cache trends/comparison, offline log analysis, Markdown/PR-comment sharing,
the composite Action, the config layer with user patterns, four new built-in
languages, and run-metadata cache reads. Automated tests cover the acceptance
criteria. A private temporary repository verified a real failed run's log
extraction and history matching, `gh last` / `gh pr` / `gh patterns` /
`gh compare`, the composite Action writing a full report to Step Summary, and
PR comment created→updated idempotency with no masking of the original
failure. The original end-to-end run used a local composite-action copy of the
verified working tree; a later smoke test (2026-12-29, private repo
`TBNLZLDYD/ci-context-smoke-20261229-133452`, run 52457983664) verified the
published `@v0.4.0` tag form. 0.4.1 is a packaging/metadata patch: the Action
carries Marketplace-ready metadata and docs/examples reference `@v0.4.1`;
CLI behaviour is unchanged. The Action is listed on the
[GitHub Marketplace](https://github.com/marketplace/actions/ci-context-failure-report).
There is no
`architecture.md`; this file, the README, and `docs/PRD.md` are the current
sources of truth.

## Commands

```bash
# Setup
uv sync --dev

# Run CLI
uv run ci-context --version
uv run ci-context gh run 12345
uv run ci-context gh run 12345 --markdown
uv run ci-context gh run 12345 --comment
uv run ci-context gh last
uv run ci-context gh pr 123
uv run ci-context gh patterns                # pure cache view (no network/token)
uv run ci-context gh patterns --scan 20
uv run ci-context gh compare 12345 12346
uv run ci-context log ./build.log --json
uv run ci-context gh recent
uv run ci-context gh repo owner/repo

# Lint
uv run ruff check .

# Type check
uv run mypy src/

# Test (all)
uv run pytest

# Test (single file / specific test)
uv run pytest tests/test_extractor.py
uv run pytest tests/test_extractor.py::test_function_name -v

# Run as module
uv run python -m ci_context
```

## Architecture

### Data Flow

```
CLI (Typer: cli/main.py + cli/gh.py + cli/log.py + cli/cache.py)
  -> config/ (path, token, [[patterns]] validation; shared by auth and CLI)
  -> github/auth.py (token: CLI arg -> config file -> gh auth token)
  -> github/client.py (PyGithub + httpx wrapper with rate-limit + retry)
    -> github/{runs,jobs,commits,prs}.py (module functions, receive client as first arg)
  -> cli helpers (thin): run/last/pr share report_builder.assemble_failure_report;
     selection.py picks newest failed run; patterns/compare use cache + insights
  -> report_builder.py (cross-job error merge + history/active scan + cache read/write + compare cache)
    -> config/ -> analysis/patterns.py applies user pattern overrides
    -> analysis/normalizer.py (strip ANSI/timestamps/noise from raw logs)
    -> analysis/extractor.py (multi-pattern regex error extraction)
    -> analysis/fingerprint.py (normalize + SHA256 hash for matching)
    -> analysis/matcher.py (find recurring errors across historical runs)
    -> analysis/comparison.py (new / exact|similar persisting / resolved)
    -> cache/db.py (SQLite fingerprints, per-attempt scans, attempt-keyed run metadata,
       aggregate_patterns coverage/repeated-error query, single-transaction writeback)
  -> models/ (FailureReport plus Pattern/Compare/Offline report dataclasses)
  -> output/{rich_renderer,json_renderer,markdown_renderer,insight_renderer,offline_renderer}.py

ci-context log <path|-> -> cli/log.py -> offline.py (decode/normalizer/extractor only;
  no GitHubClient, no resolve_token, no cache access) -> offline/json renderers

github/prs.py also owns comment marker / idempotent comment upsert;
action.yml + examples/ci-context-report.yml compose the CLI into Step Summary.
```

### Key Design Decisions

- **PyGithub over `gh` CLI wrapper** -- type safety, no external tool dependency, finer API control
- **Module functions over client methods** -- `runs.py`/`jobs.py` etc. are standalone functions that receive `GitHubClient` as first arg, keeping client thin
- **GitHubClient owns two HTTP engines** -- `_pygithub` (PyGithub for typed API) + `_httpx_client` (httpx for job log downloads that PyGithub doesn't support). Callers therefore see both `GithubException` and httpx/requests exception types; history scanning degrades per-run on either
- **`requests` is a declared direct dependency** -- PyGithub's underlying engine; we patch `requests.sessions.get_environ_proxies` (proxy suppression) and catch `requests.exceptions.RequestException`, so we rely on its API surface directly, not just transitively
- **Report assembly lives in `report_builder.py`, not the CLI** -- cross-job merge, history scan, and cache read/write are business logic; `cli/gh.py` stays a thin shell (auth -> validate -> assemble -> render)
- **Regex extraction over AI** -- deterministic, zero cost, fast, auditable
- **SQLite cache** over JSON files -- structured queries, indexing, atomic writes; lives at `~/.cache/ci-context/history.db`
- **Python 3.11 minimum** -- uses `tomllib`, `match` statements, modern type hints
- **Token from config file** -- `~/.config/ci-context/config.toml` (or `%APPDATA%/ci-context/config.toml` on Windows), NOT from env vars
- **Shared report assembly** -- `gh run`, `gh last`, and `gh pr` all call `report_builder.assemble_failure_report`; the CLI only validates flags, resolves identity, selects a run, and dispatches output
- **Selection is pure and deterministic** -- `selection.select_latest_failed_run` sorts failures by `(created_at, id)`; `gh pr` always passes the current head SHA to the listing API and never falls back
- **Cache-only means cache-only** -- `gh patterns` without `--scan` branches before token resolution/client creation; offline `log` imports neither cache nor GitHub code paths
- **Coverage before conclusions** -- pattern output carries complete-scan count, scan window, occurrence window, and filters; empty views explain scope and next steps rather than saying "no errors"
- **Idempotent comments** -- PR comments carry a per-run hidden marker and are updated via PATCH; writes bypass retry to avoid duplicate creates, and all failures degrade to warnings
- **Config validation is per rule** -- invalid user patterns are skipped with named-field warnings; built-ins are rebuilt on each apply so overrides are idempotent; regex count/length and nested/ambiguous quantifiers are bounded

### Module Map

| Package | Purpose | Status |
| ------- | ------- | ------ |
| `cli/` | Typer commands. `main.py` = root app + `gh`/`cache` sub-typers + `log`. `gh.py` = thin command layer: `run` / `last` / `pr` / `patterns` / `compare` / `recent` / `repo`; shared rendering/config helpers. `log.py` = offline root command. `cache.py` = `stats`/`clear`/`purge`. `repo_utils.py` = git remote -> owner/repo inference. | Done |
| `config/` | Rebuilt config layer: platform path resolution, token/TOML parsing, POSIX permission warning, `[[patterns]]` parsing and field/regex/resource validation. `auth.py` and CLI pattern loading use it. | Done |
| `github/` | All GitHub API interaction. `client.py` owns PyGithub + httpx instances, rate-limit tracking, retry, and process-scoped proxy suppression (restored on close). `auth.py` resolves token through config. `exceptions.py` = AuthError, RateLimitError, RunNotFoundError, AttemptNotFoundError, PRNotFoundError. `runs.py` caches completed run metadata per attempt and lists by optional `head_sha`; `prs.py` gets PR head SHA and owns comment marker/upsert. `--attempt` uses attempt-specific REST metadata and jobs; no latest fallback. | Done |
| `report_builder.py` | `assemble_failure_report()` shared by run/last/pr; `extract_errors_from_jobs()`; `build_history()`; `scan_recent_failed_runs()` active scan (progress callback, partial-scan retry, rate-limit stop); `cache_extraction_result()` for compare. Never prints; callers surface warnings. | Done |
| `selection.py` | Pure newest-failure selection plus sorted alternatives; no I/O. | Done |
| `analysis/` | normalizer/patterns/extractor/fingerprint/matcher/comparison. Built-ins include Rust/C#/Ruby/PHP; Python/Ruby Traceback context guards keep languages isolated. User rules are merged via `apply_user_patterns`. `comparison.compare_error_lists` uses fingerprint exact matches first, then greedy same-type similarity >0.8. | Done |
| `models/` | Pure dataclasses for FailureReport, fingerprint/history context, plus PatternReport/Coverage/Aggregate, CompareError/ComparedRun/Persisting/RunComparison, OfflineReport. | Done |
| `output/` | Rich terminal, JSON, Markdown, insight terminal and offline renderers. Markdown has no ANSI and preserves warnings/confidence/Quick Actions; offline renderers never show GitHub-only sections. Color is pinned to the explicit `no_color` flag for captured terminal output. | Done |
| `cache/` | SQLite four tables. `run_metadata` is keyed by `(run_id, repo, attempt)` (schema v3) and consulted by `get_run`. `aggregate_patterns()` returns complete/fresh-scan coverage plus per-fingerprint counts/latest run; only `status='complete'` rows qualify. `parse_since_days()` validates `Nd` windows. | Done |
| `offline.py` | Bytes -> decode (UTF-8 BOM / chosen encoding) -> shared truncate + normalizer + extractor. Rejects unknown encodings/languages with actionable `OfflineLogError`; never touches GitHub/cache. | Done |
| `action.yml` / `examples/` | Composite action runs the checked-out CLI and appends Markdown to `$GITHUB_STEP_SUMMARY`; docs example runs it after a failed job with read-only permissions. | Done |

### Error Extraction Pipeline (Implemented)

1. `normalizer.py` -- strip ANSI codes, GHA timestamp prefixes, `##[section]`/`::group::`/`::endgroup::` markers; collapse consecutive blank lines; preserve original line numbers
2. `patterns.py` -- `ErrorPattern` dataclass: `start_pattern` (detect block start) -> `message_pattern` (extract message) -> `location_pattern` (extract file:line; 0/1/2 groups for users, PRD example's 3-group file:line:col normalized to file:line) -> `end_condition` (block boundary). Optional `context_pattern` rejects another language's exception line, `end_pattern` stops on content (Go panic stacks), `location_select="last"` picks the innermost Python frame. Built-ins cover Python/Go/Java/Node/Shell/generic plus Rust/C#/Ruby/PHP.
3. `extractor.py` -- scan multi-line block patterns first, then single-line patterns (tail-first within each pass), match patterns, deduplicate by (error_type + message), assign confidence (high/medium/low), cap at 10 errors. Python has a bare-exception fallback for lines without a Traceback; Node shared exception names require a JS stack/Uncaught context unless `language` is explicit.
4. `report_builder.py` -- merge errors across jobs by (error_type, message), re-sort by confidence, re-apply the 10-error cap
5. `fingerprint.py` -- normalize values in error messages (numbers->`<NUM>`, paths->`<ROOT>/`, SHAs->`<SHA>`), lowercase, SHA256 first 16 hex chars
6. `matcher.py` -- exact match uses the SHA fingerprint; `[SIMILAR]` compares normalized messages of the same error_type (Levenshtein similarity > 0.8); otherwise `[NEW]`
7. `comparison.py` -- a run-to-run variant: exact fingerprint pairing first, then greedy best-similarity pairing within the same error_type; unmatched B is new, unmatched A is resolved.

## Known Bugs

None currently known. The 2026-12-27 audit fixes are covered by the test suite (attempt endpoints, cache TTL/scan records, pattern isolation, warnings, etc.).

## Verification Notes

- NFR-9 was exercised in the private temporary repository
  `TBNLZLDYD/ci-context-e2e-20261229-1240` (run 52451024107 / push run
  52451457881), which was deleted after verification.
- The e2e used `uses: ./ci-context-action` with the current working tree copied
  into the temp repo, before the 0.4.0 commits and release tag existed. The
  published `@v0.4.0` tag was smoke-tested afterwards in the private temp repo
  `TBNLZLDYD/ci-context-smoke-20261229-133452` (run 52457983664; private temp
  repo, still present because the current `gh` token lacks `delete_repo`):
  `test` failed as intended, `report` succeeded, the overall run stayed
  `failure`, and the Step Summary held the full report.
- A real run found that putting `if: failure()` on the Action step inside a
  dedicated `needs` job skips it (no earlier step failed in that job). The
  example and docs now put the condition on the job only; `tests/test_action.py`
  guards this.
- Run the Action in a separate `report` job after the failing job. Inside the
  still-running failing job its conclusion is not yet `failure`, so it is not
  part of the failed-job set whose logs are extracted.
- Marketplace metadata (`branding`, description under 125 characters, author)
  is in `action.yml`. The Action (`ci-context Failure Report`) is listed on the
  GitHub Marketplace as of v0.4.1; publishing a future release to the
  Marketplace still requires ticking "Publish this Action to the GitHub
  Marketplace" while creating that release in the GitHub UI.

`run_metadata` is no longer a missing feature: completed snapshots are cached by attempt and consulted by `get_run` within the 7-day TTL.

## Accepted Trade-offs

| Trade-off | Location | Why it stands |
| --------- | -------- | ------------- |
| Process-wide `requests` proxy patch | `github/client.py` | PyGithub exposes no lever to disable env/registry proxy detection on its lazily built Session; patching `get_environ_proxies` is the only reliable fix for SSL MITM by dev-sidecar/Clash. Fully restored on `close()` and on `__init__` failure. Side effect is acceptable for a short-lived CLI; a long-running host importing this library loses system-proxy use for other requests calls while a client is alive |
| Two HTTP engines -> two exception families | `github/client.py` + `report_builder.py` | PyGithub cannot download job logs, so httpx stays. History scanning normalizes handling by degrading per-run on any transport exception from either engine; a deeper exception-translation layer was judged not worth the indirection at this size |
| Run metadata snapshot can lag a rerun | `github/runs.py` + `cache/db.py` | The cache key includes attempt and completed runs are reused for up to 7 days; without an API call there is no way to learn that a new attempt appeared. This follows the PRD 0.2 prerequisite/backlog; in-progress runs are deliberately not cached |
| Conservative user-regex rejection | `config/__init__.py` | Python's `re` has no match timeout and no new dependency is added. User rules are bounded (count/length/repetition) and quantified groups containing repeats or alternation are rejected statically; the trade-off is that some safe but complex regexes must be written more simply |
| Three-group location example accepted | `config/__init__.py` + `analysis/patterns.py` | PRD FR-5.2 says 0/1/2 groups but its copy-paste example uses file/line/column (3). We accept up to 3 and normalize to file:line so the documented example works; existing 0/1/2 forms are unchanged |

## Conventions

- Commit messages: `type: short summary` + blank line + detailed description (English)
- Comments explain **why**, never repeat **what the code does** — and stay short; decision debates belong in docs/archived, not in code
- Package manager: **uv** with venv (never global pip install)
- Test framework: **pytest** runner with unittest-style `TestCase` classes
- Line length: 100 (ruff enforced)
- Ruff rule set: E, F, I, N, UP, B, SIM, RUF
- mypy: `strict = true`
