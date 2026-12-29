"""Tests for the shareable Markdown renderer (render_markdown)."""

import unittest
from datetime import datetime, timedelta, timezone

from ci_context.models import (
    ChangedFile,
    CommitInfo,
    ExtractedError,
    FailureReport,
    HistoryReport,
    JobLogCoverage,
    PatternMatch,
    PRInfo,
    ReportWarning,
    ReviewComment,
    WorkflowRunInfo,
)
from ci_context.output.markdown_renderer import render_markdown
from ci_context.output.rich_renderer import render_report

_ANSI_ESC = "\x1b"
_SGR_RED = "\x1b[31m"
_SGR_RESET = "\x1b[0m"


def _ansi(text: str) -> str:
    """Wrap text in an SGR color pair, like a raw CI log line would."""
    return f"{_SGR_RED}{text}{_SGR_RESET}"


def _make_run(**overrides: object) -> WorkflowRunInfo:
    """Build a fixed WorkflowRunInfo; tests override only what they assert on."""
    defaults: dict[str, object] = {
        "id": 12345,
        "status": "completed",
        "conclusion": "failure",
        "workflow_name": "CI Pipeline",
        "head_sha": "0123456789abcdef",
        "event": "push",
        "created_at": datetime(2026, 1, 1, 12, 0, 0),
        "url": "https://github.com/owner/repo/actions/runs/12345",
        "attempt": 2,
        "duration_seconds": 3661.0,
    }
    defaults.update(overrides)
    return WorkflowRunInfo(**defaults)  # type: ignore[arg-type]


def _make_error(**overrides: object) -> ExtractedError:
    """Build a fixed ExtractedError; tests override only what they assert on."""
    defaults: dict[str, object] = {
        "error_type": "Python Traceback",
        "message": "ValueError: boom",
        "file_location": "src/main.py:42",
        "confidence": "high",
        "raw_lines": ["RAW_LINE_ONE", "RAW_LINE_TWO", "RAW_LINE_THREE"],
        "occurrence_count": 3,
        "step_name": "build",
    }
    defaults.update(overrides)
    return ExtractedError(**defaults)  # type: ignore[arg-type]


def _make_full_report() -> FailureReport:
    """Build a report with every context source populated."""
    return FailureReport(
        run=_make_run(),
        errors=[_make_error()],
        commit=CommitInfo(
            sha="0123456789abcdef",
            message="fix the build\n\nsecond line of body",
            author="alice",
            changed_files=[
                ChangedFile(path="src/main.py", additions=10, deletions=2),
            ],
        ),
        pr=PRInfo(
            number=7,
            title="Fix build",
            author="bob",
            status="open",
            review_state="approved",
            latest_reviews=[
                ReviewComment(author="bob", body="lgtm", created_at="2026-01-01T00:00:00Z"),
            ],
            body_snippet="Fixes the build",
        ),
        history=HistoryReport(
            total_runs_analyzed=20,
            failure_rate="40%",
            recent_failure_rate="60%",
            trend="increasing",
            pattern_matches=[
                PatternMatch(
                    fingerprint="abc123",
                    match_type="exact",
                    occurrence_count=5,
                    first_seen="2026-01-01",
                    last_seen="2026-01-05",
                    related_runs=[1, 2],
                    commit_pattern_hint="Followed dependency updates",
                ),
            ],
            eligible_runs=8,
            recent_eligible_runs=4,
        ),
        warnings=[
            ReportWarning(source="job_logs", message="log missing"),
            ReportWarning(source="history", message="history partial"),
        ],
        log_coverage=JobLogCoverage(total_jobs=3, fetched_jobs=2, failed_job_ids=[17, 18]),
    )


class TestMarkdownStructure(unittest.TestCase):
    """Verify every report section and the Data Gaps block are present."""

    def test_full_report_contains_all_sections(self):
        out = render_markdown(_make_full_report())
        for expected in (
            "# CI Failure Report",
            "## Run Overview",
            "## Data Gaps & Warnings",
            "## Extracted Errors (1 found)",
            "## Commit Context",
            "## PR Context",
            "## History Pattern",
            "## Quick Actions",
            "### Python Traceback",
        ):
            self.assertIn(expected, out, f"missing section: {expected}")

    def test_sections_appear_in_documented_order(self):
        out = render_markdown(_make_full_report())
        titles = (
            "Run Overview",
            "Data Gaps & Warnings",
            "Extracted Errors",
            "Commit Context",
            "PR Context",
            "History Pattern",
            "Quick Actions",
        )
        positions = [out.index(f"## {title}") for title in titles]
        self.assertEqual(positions, sorted(positions))

    def test_warnings_and_coverage_gap_rendered_before_errors(self):
        out = render_markdown(_make_full_report())
        self.assertIn(
            "Job logs: 2 of 3 read; missing job ids: 17, 18", out
        )
        self.assertIn("- **[job_logs]** log missing", out)
        self.assertIn("- **[history]** history partial", out)
        self.assertLess(
            out.index("## Data Gaps & Warnings"), out.index("## Extracted Errors")
        )

    def test_coverage_gap_alone_creates_warnings_section(self):
        report = FailureReport(
            run=_make_run(),
            log_coverage=JobLogCoverage(
                total_jobs=3, fetched_jobs=1, failed_job_ids=[]
            ),
        )
        out = render_markdown(report)
        self.assertIn("## Data Gaps & Warnings", out)
        self.assertIn("Job logs: 1 of 3 read; missing job ids: unknown", out)

    def test_data_gaps_section_omitted_when_complete_and_no_warnings(self):
        complete = FailureReport(
            run=_make_run(),
            log_coverage=JobLogCoverage(total_jobs=2, fetched_jobs=2),
        )
        for report in (complete, FailureReport(run=_make_run())):
            with self.subTest(report=report):
                self.assertNotIn("Data Gaps & Warnings", render_markdown(report))

    def test_run_overview_fields_rendered(self):
        out = render_markdown(_make_full_report())
        for expected in (
            "- Run: **#12345**",
            "- Workflow: CI Pipeline",
            "- Conclusion: failure",
            "- Attempt: 2",
            "- Triggered by: push",
            "- Head SHA: `0123456789abcdef`",
            "- Created: 2026-01-01 12:00:00",
            "- Duration: 1h 1m",
            "- URL: https://github.com/owner/repo/actions/runs/12345",
        ):
            self.assertIn(expected, out)

    def test_duration_formatting_branches(self):
        cases = [
            (None, "N/A"),
            (59.0, "59s"),
            (600.0, "10m 0s"),
            (3661.0, "1h 1m"),
        ]
        for seconds, expected in cases:
            with self.subTest(duration=seconds):
                report = FailureReport(run=_make_run(duration_seconds=seconds))
                self.assertIn(f"- Duration: {expected}", render_markdown(report))

    def test_aware_timestamp_is_normalized_to_utc(self):
        aware = datetime(
            2026, 1, 1, 20, 0, tzinfo=timezone(timedelta(hours=8))
        )
        out = render_markdown(FailureReport(run=_make_run(created_at=aware)))
        self.assertIn("- Created: 2026-01-01 12:00:00", out)

    def test_naive_timestamp_treated_as_utc(self):
        out = render_markdown(
            FailureReport(run=_make_run(created_at=datetime(2026, 1, 1, 12, 0, 0)))
        )
        self.assertIn("- Created: 2026-01-01 12:00:00", out)


class TestMarkdownPlainText(unittest.TestCase):
    """Verify Markdown output is pure text with all ANSI input removed."""

    def test_full_report_is_free_of_ansi(self):
        self.assertNotIn(_ANSI_ESC, render_markdown(_make_full_report()))

    def test_ansi_in_input_fields_is_stripped(self):
        report = FailureReport(
            run=_make_run(
                workflow_name=_ansi("CI Pipeline"),
                event=_ansi("push"),
                head_sha=_ansi("0123456789abcdef"),
                url=_ansi("https://github.com/owner/repo/actions/runs/12345"),
            ),
            errors=[
                _make_error(
                    error_type=_ansi("Python Traceback"),
                    message=_ansi("ValueError: boom"),
                    file_location=_ansi("src/main.py:42"),
                    raw_lines=[_ansi("RAW_LINE_ONE")],
                    step_name=_ansi("build"),
                )
            ],
            warnings=[ReportWarning(source=_ansi("job_logs"), message=_ansi("log missing"))],
            commit=CommitInfo(
                sha=_ansi("0123456789abcdef"),
                message=_ansi("fix the build"),
                author=_ansi("alice"),
                changed_files=[
                    ChangedFile(path=_ansi("src/main.py"), additions=1, deletions=1),
                ],
            ),
            pr=PRInfo(
                number=7,
                title=_ansi("Fix build"),
                author=_ansi("bob"),
                status="open",
                review_state="approved",
                latest_reviews=[
                    ReviewComment(author=_ansi("bob"), body=_ansi("lgtm"), created_at=""),
                ],
                body_snippet=_ansi("Fixes the build"),
            ),
            history=HistoryReport(
                total_runs_analyzed=20,
                failure_rate="40%",
                recent_failure_rate="60%",
                trend="increasing",
                pattern_matches=[
                    PatternMatch(
                        fingerprint=_ansi("abc123"),
                        match_type=_ansi("exact"),
                        occurrence_count=5,
                        first_seen="2026-01-01",
                        last_seen="2026-01-05",
                        commit_pattern_hint=_ansi("Followed dependency updates"),
                    ),
                ],
            ),
            log_coverage=JobLogCoverage(total_jobs=3, fetched_jobs=2, failed_job_ids=[17]),
        )
        out = render_markdown(report)
        self.assertNotIn(_ANSI_ESC, out)
        for expected in (
            "CI Pipeline",
            "ValueError: boom",
            "src/main.py:42",
            "RAW_LINE_ONE",
            "log missing",
            "fix the build",
            "Fix build",
            "Fixes the build",
            "Followed dependency updates",
            "abc123",
        ):
            self.assertIn(expected, out)

    def test_non_sgr_terminal_sequences_are_stripped(self):
        report = FailureReport(
            run=_make_run(),
            errors=[
                _make_error(
                    raw_lines=[
                        "\x1b[2K\x1b[31mclean me\x1b[0m",
                        "\x1b]8;;https://example.com\x07link\x1b]8;;\x07",
                    ]
                )
            ],
        )
        out = render_markdown(report)
        self.assertNotIn(_ANSI_ESC, out)
        self.assertIn("clean me", out)
        self.assertIn("link", out)


class TestMarkdownErrors(unittest.TestCase):
    """Verify error metadata, raw-line caps, and empty-list handling."""

    def test_error_metadata_rendered(self):
        out = render_markdown(_make_full_report())
        for expected in (
            "### Python Traceback",
            "- Confidence: **high**",
            "- Message: ValueError: boom",
            "- File: `src/main.py:42`",
            "- Step: build",
            "- Occurrence: 3",
            "```text",
            "RAW_LINE_ONE",
            "RAW_LINE_TWO",
            "RAW_LINE_THREE",
        ):
            self.assertIn(expected, out)

    def test_file_and_step_omitted_when_absent(self):
        report = FailureReport(
            run=_make_run(),
            errors=[_make_error(file_location=None, step_name="")],
        )
        out = render_markdown(report)
        self.assertNotIn("File:", out)
        self.assertNotIn("Step:", out)
        self.assertIn("- Occurrence: 3", out)
        self.assertIn("- Message: ValueError: boom", out)

    def test_empty_errors_renders_placeholder(self):
        out = render_markdown(FailureReport(run=_make_run(), errors=[]))
        self.assertIn("## Extracted Errors (0 found)", out)
        self.assertIn("_No errors extracted._", out)

    def test_multiple_errors_all_rendered(self):
        report = FailureReport(
            run=_make_run(),
            errors=[
                _make_error(error_type="Python Traceback", message="ValueError: boom"),
                _make_error(
                    error_type="npm Error",
                    message="ERR_MODULE_NOT_FOUND",
                    file_location="index.js:1",
                    confidence="low",
                    raw_lines=["NPM_RAW"],
                    step_name="node",
                ),
            ],
        )
        out = render_markdown(report)
        self.assertIn("## Extracted Errors (2 found)", out)
        self.assertIn("### Python Traceback", out)
        self.assertIn("### npm Error", out)
        self.assertIn("- Confidence: **low**", out)
        self.assertIn("- File: `index.js:1`", out)
        self.assertIn("NPM_RAW", out)

    def test_error_lines_zero_hides_all_raw_lines(self):
        out = render_markdown(_make_full_report(), error_lines=0)
        for raw in ("RAW_LINE_ONE", "RAW_LINE_TWO", "RAW_LINE_THREE", "```text"):
            self.assertNotIn(raw, out)

    def test_error_lines_negative_hides_all_raw_lines(self):
        out = render_markdown(_make_full_report(), error_lines=-1)
        self.assertNotIn("RAW_LINE_ONE", out)
        self.assertNotIn("```text", out)

    def test_error_lines_one_shows_only_first_raw_line(self):
        out = render_markdown(_make_full_report(), error_lines=1)
        self.assertIn("RAW_LINE_ONE", out)
        self.assertNotIn("RAW_LINE_TWO", out)
        self.assertNotIn("RAW_LINE_THREE", out)

    def test_default_error_lines_caps_at_five(self):
        report = FailureReport(
            run=_make_run(),
            errors=[_make_error(raw_lines=[f"RAW_{i}" for i in range(8)])],
        )
        out = render_markdown(report)
        for i in range(5):
            self.assertIn(f"RAW_{i}", out)
        for i in range(5, 8):
            self.assertNotIn(f"RAW_{i}", out)


class TestMarkdownContextPlaceholders(unittest.TestCase):
    """Verify missing context produces placeholders instead of fake data."""

    def test_missing_context_uses_placeholders_and_keeps_sections(self):
        report = FailureReport(run=_make_run())
        out = render_markdown(report)
        for expected in (
            "## Run Overview",
            "## Extracted Errors (0 found)",
            "_No errors extracted._",
            "## Commit Context",
            "_No commit context available._",
            "## PR Context",
            "_No PR context available._",
            "## History Pattern",
            "_History analysis skipped._",
            "## Quick Actions",
            "gh run view 12345 --repo owner/repo --attempt 2 --log",
            "gh run rerun 12345 --repo owner/repo --failed",
        ):
            self.assertIn(expected, out)
        self.assertNotIn("gh browse", out)
        self.assertNotIn("gh pr view", out)
        self.assertNotIn("Data Gaps & Warnings", out)

    def test_commit_and_pr_context_fields_rendered(self):
        out = render_markdown(_make_full_report())
        for expected in (
            "- SHA: `0123456789abcdef`",
            "- Message: fix the build",
            "- Author: alice",
            "- `src/main.py` (+10 / -2)",
            "- PR: **#7** — Fix build",
            "- Author: bob",
            "- Status: open",
            "- Review state: approved",
            "- Body: Fixes the build",
            "- Review by bob: lgtm",
        ):
            self.assertIn(expected, out)
        # Only the commit subject belongs in the summary, not the message body.
        self.assertNotIn("second line of body", out)

    def test_history_fields_and_failure_rates_rendered(self):
        out = render_markdown(_make_full_report())
        for expected in (
            "- Runs analyzed: 20",
            "- **[exact]** `abc123` — occurred 5 times",
            "  - First: 2026-01-01 · Last: 2026-01-05",
            "  - Followed dependency updates",
            "- Failure rate: 40% overall · 60% recent · trend: increasing",
            "- Rates based on 8 completed run(s); 4 in the recent window.",
        ):
            self.assertIn(expected, out)

    def test_history_without_eligible_runs_omits_coverage_line(self):
        report = FailureReport(
            run=_make_run(),
            history=HistoryReport(
                total_runs_analyzed=0,
                failure_rate="0%",
                recent_failure_rate="0%",
                trend="stable",
            ),
        )
        out = render_markdown(report)
        self.assertIn("- Runs analyzed: 0", out)
        self.assertNotIn("Rates based on", out)

    def test_quick_actions_include_commit_and_pr_when_present(self):
        out = render_markdown(_make_full_report())
        self.assertIn("gh browse 0123456 --repo owner/repo", out)
        self.assertIn("gh pr view 7 --repo owner/repo", out)

    def test_quick_actions_use_placeholder_for_malformed_url(self):
        report = FailureReport(
            run=_make_run(url="not-a-valid-url"),
            commit=CommitInfo(
                sha="0123456789abcdef",
                message="fix the build",
                author="alice",
                changed_files=[],
            ),
        )
        out = render_markdown(report)
        self.assertIn("gh browse 0123456 --repo <owner/repo>", out)

    def test_attempt_zero_omits_attempt_flag(self):
        report = FailureReport(run=_make_run(attempt=0))
        out = render_markdown(report)
        self.assertIn("gh run view 12345 --repo owner/repo --log", out)
        self.assertNotIn("--attempt", out)


class TestMarkdownParityWithTerminal(unittest.TestCase):
    """Verify Markdown keeps the key information the terminal report shows."""

    def test_key_terminal_information_appears_in_both_renderers(self):
        report = _make_full_report()
        terminal = render_report(report, no_color=True)
        markdown = render_markdown(report)
        keys = (
            "CI Failure Report",
            "Run Overview",
            "12345",
            "CI Pipeline",
            "failure",
            "push",
            "0123456",
            "2026-01-01 12:00:00",
            "1h 1m",
            "Attempt: 2",
            "Data Gaps & Warnings",
            "2 of 3 read",
            "17, 18",
            "[job_logs]",
            "log missing",
            "[history]",
            "history partial",
            "Extracted Errors (1 found)",
            "high",
            "Python Traceback",
            "ValueError: boom",
            "File:",
            "src/main.py:42",
            "Step: build",
            "Occurrence: 3",
            "RAW_LINE_ONE",
            "RAW_LINE_TWO",
            "RAW_LINE_THREE",
            "Commit Context",
            "fix the build",
            "alice",
            "src/main.py",
            "+10",
            "-2",
            "PR Context",
            "Fix build",
            "open",
            "approved",
            "bob",
            "lgtm",
            "History Pattern",
            "abc123",
            "exact",
            "5",
            "First: 2026-01-01",
            "Followed dependency updates",
            "40% overall",
            "60% recent",
            "increasing",
            "Quick Actions",
            "gh run view 12345 --repo owner/repo --attempt 2 --log",
            "gh run rerun 12345 --repo owner/repo --failed",
            "gh browse 0123456 --repo owner/repo",
            "gh pr view 7 --repo owner/repo",
        )
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, terminal)
                self.assertIn(key, markdown)


if __name__ == "__main__":
    unittest.main()
