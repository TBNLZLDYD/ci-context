# Changelog

All notable changes to ci-context are documented here.

## [0.4.1] - 2026-12-29

Packaging and metadata patch; CLI behaviour is unchanged from 0.4.0.

- Prepared the composite Action for a GitHub Marketplace listing: the top-level
  description is now under the 125-character limit, `author` and `branding`
  (Feather `file-text`, orange) are declared, and setup-uv caching is disabled
  because the action checkout is not the caller's workspace.
- The Action usage comment now shows the verified separate `report` job form.
- README (English and Chinese) opens with the GitHub Action quick start.
- Documented the smoke test of the published `@v0.4.0` Action; the README and
  examples now reference `@v0.4.1`.
- Listed `ci-context Failure Report` on the
  [GitHub Marketplace](https://github.com/marketplace/actions/ci-context-failure-report).

## [0.4.0] - 2026-12-29

This release consolidates the complete PRD scope planned for 0.2.0, 0.3.0 and
0.4.0, while preserving the existing `gh run` / `gh recent` / `gh repo` /
`cache` command semantics and JSON fields.

### 0.2.0 scope: entry points, trends, comparison and cache prerequisite

- `gh last` selects the newest failed run in the bounded recent window.
- `gh pr <number>` resolves the current PR head and never falls back to an
  older commit; multiple candidates are reported on stderr.
- Shared report assembly for run / last / pr, with selection kept in a pure,
  unit-tested module.
- `gh patterns` aggregates repeated errors from fresh complete cached scans;
  the pure cache view needs no token or network. Output includes complete-scan
  coverage, scan/error time windows, attempt-aware counts, run counts,
  first/last times, latest run and fingerprint.
- `gh patterns --scan [N]` (default 10, bounded) reuses and populates the
  history cache, surfaces progress/warnings on stderr, retries partial scans,
  and excludes them from aggregation.
- `gh compare` reports new / exact-persisting / similar-persisting / resolved
  errors with optional attempts, stable JSON, and cache writeback.
- Completed run metadata is now cached per `(run_id, repo, attempt)` and
  consulted by `get_run`; the cache schema is version 3. In-progress runs are
  not cached.

### 0.3.0 scope: offline logs and sharing

- `ci-context log <path>` (or `-` for stdin) analyzes local logs with no
  network, token, or GitHub cache access. Supports encodings with BOM handling,
  language filtering, error-line caps, and shared head/tail truncation.
- Offline JSON/terminal output contains only offline data plus locally computed
  fingerprints; no GitHub sections or fabricated fields.
- `gh run --markdown` renders every section, warning, confidence level and
  Quick Actions without ANSI; combining it with `--json` is a usage error.
- `gh run --comment` creates/updates one marked Markdown comment per run;
  failures and missing PRs degrade to warnings while the report and exit code
  0 are preserved. Comment content is Markdown even when stdout is JSON.
- Added the composite `action.yml` and `examples/ci-context-report.yml`:
  failure-triggered Step Summary report, self-contained checkout execution,
  minimal read permissions and no masking of the original failure.

### 0.4.0 scope: extensible patterns and new languages

- Rebuilt the config package: path resolution, token, permission check,
  `[[patterns]]` parsing and validation shared by auth and CLI commands.
- Custom rules support start/message/location/end/context regex fields,
  end-condition/block-size/location-select enums, override-by-(language,name),
  append otherwise, and idempotent rebuilds.
- Invalid rules are skipped individually with warnings naming the rule and
  field; token and valid rules still load.
- Resource protection: 50 rules, 500 regex chars, 10,000 bounded repetitions,
  plus static rejection of nested/ambiguous quantifiers on large logs.
- Built-in Rust, C#, Ruby and PHP patterns with realistic fixtures and
  positive/negative/isolation tests.
- Documentation updated across README (English and Chinese), EXAMPLES, AGENTS
  and this changelog. A 0.4.0 release post was added to the blog
  (`blog/_posts/2026-12-29-ci-context-0-4-0.md`).

### Verification

- Automated gates: full pytest suite, `ruff check .`, `mypy src/`.
- Real GitHub verification: an initial
  read-only smoke on the existing repository (including expired-log HTTP 410
  degradation), followed by a private temporary repository created at the
  user's request. The temporary repository verified live failed-run error
  extraction (Python Traceback, high confidence), real history matching
  (exact occurrence across runs), `gh last`, `gh pr`, `gh patterns --scan`
  and cache-only mode, `gh compare` exact persistence, the composite Action
  writing every Markdown section to a real Step Summary, and a real PR
  comment being created then updated in place (exactly one marked comment).
- The temporary verification used the current uncommitted working tree copied
  into the private repository as a local composite action. The remote
  `uses: TBNLZLDYD/ci-context@v0.4.0` tag form was smoke-tested afterwards
  (run 52457983664): the failing test job stayed failed, the report job
  succeeded, and the Step Summary contained the full report.

### Known limitations

- PR comment bodies are updated in place using issue comments; the lookup is
  bounded to 10 pages of 100 comments.
- `--since` accepts day windows (`Nd`) within the 3650-day / cache-TTL bounds.
- Python's standard regex engine has no timeout; user-rule safety therefore
  uses conservative static rejection plus count/length/input-size limits.
