"""Terminal rendering tests for pattern trends and run comparisons."""

from __future__ import annotations

import unittest

from ci_context.models import (
    ComparedRun,
    CompareError,
    PatternAggregate,
    PatternCoverage,
    PatternReport,
    PersistingError,
    ReportWarning,
    RunComparison,
)
from ci_context.output.insight_renderer import render_comparison, render_patterns

_ANSI = "\x1b["


def _error(
    fingerprint: str,
    message: str,
    *,
    error_type: str = "Python Traceback",
    location: str | None = None,
) -> CompareError:
    return CompareError(
        fingerprint=fingerprint,
        error_type=error_type,
        message=message,
        normalized_message=message.lower(),
        file_location=location,
        confidence="high",
    )


class TestRenderPatterns(unittest.TestCase):
    def _report(self, patterns: list[PatternAggregate]) -> PatternReport:
        return PatternReport(
            repo="owner/repo",
            workflow="ci.yml",
            since="7d",
            coverage=PatternCoverage(
                complete_scans=4,
                scan_time_start="2026-01-01T00:00:00Z",
                scan_time_end="2026-01-03T00:00:00Z",
                occurrence_time_start="2026-01-01T00:00:00Z",
                occurrence_time_end="2026-01-02T00:00:00Z",
            ),
            patterns=patterns,
        )

    def test_renders_table_and_discloses_coverage(self) -> None:
        output = render_patterns(
            self._report(
                [
                    PatternAggregate(
                        fingerprint="a2d5a73db56e900b",
                        error_type="Python Traceback",
                        normalized_message="valueerror: boom",
                        occurrence_count=3,
                        run_count=2,
                        first_seen="2026-01-01T00:00:00Z",
                        last_seen="2026-01-02T00:00:00Z",
                        latest_run_id=12346,
                    )
                ]
            ),
            no_color=True,
        )
        self.assertNotIn(_ANSI, output)
        self.assertIn("Repeated Error Patterns — owner/repo", output)
        self.assertIn("Coverage: 4 complete cached scan(s)", output)
        self.assertIn(
            "filters: workflow=ci.yml, since=7d", " ".join(output.split())
        )
        for expected in (
            "Count",
            "Runs",
            "Error type",
            "Normalized message",
            "First seen",
            "Last seen",
            "Latest run",
            "Fingerprint",
            "Python Traceback",
            "valueerror: boom",
            "12346",
            "a2d5a73db56e900b",
        ):
            self.assertIn(expected, output)
        self.assertIn("(run, attempt, fingerprint)", output)

    def test_color_is_opt_in_through_flag(self) -> None:
        report = self._report(
            [
                PatternAggregate(
                    fingerprint="f" * 16,
                    error_type="Go panic",
                    normalized_message="runtime error",
                    occurrence_count=1,
                    run_count=1,
                    first_seen="2026-01-01T00:00:00Z",
                    last_seen="2026-01-01T00:00:00Z",
                    latest_run_id=1,
                )
            ]
        )
        self.assertIn(_ANSI, render_patterns(report, no_color=False))

    def test_empty_report_prints_explanation_not_table(self) -> None:
        report = self._report([])
        report.coverage = PatternCoverage(complete_scans=0)
        report.message = "No complete cached scans found; run --scan."
        output = render_patterns(report, no_color=True)
        self.assertIn("Coverage: 0 complete cached scan(s)", output)
        self.assertIn("No complete cached scans found", output)
        self.assertNotIn("Fingerprint", output)
        self.assertNotIn("Count", output)


class TestRenderComparison(unittest.TestCase):
    def _comparison(self) -> RunComparison:
        exact = _error("1111111111111111", "ValueError: exact failure")
        a_similar = _error("2222222222222222", "ValueError: connection refused after timeout")
        b_similar = _error(
            "3333333333333333",
            "ValueError: connection refused after timeouts",
            location="src/b.py:2",
        )
        new = _error("4444444444444444", "npm ERR! missing script: build", error_type="npm ERR!")
        resolved = _error("5555555555555555", "ValueError: removed failure")
        return RunComparison(
            run_a=ComparedRun(100, 1, "CI", "https://github.com/o/r/actions/runs/100"),
            run_b=ComparedRun(200, 2, "CI", "https://github.com/o/r/actions/runs/200"),
            new=[new],
            persisting=[
                PersistingError("exact", 1.0, exact, exact),
                PersistingError("similar", 0.9234, a_similar, b_similar),
            ],
            resolved=[resolved],
            warnings=[ReportWarning(source="job_logs", message="log 9 missing")],
        )

    def test_all_three_groups_and_both_match_types_are_visible(self) -> None:
        output = render_comparison(self._comparison(), no_color=True)
        self.assertNotIn(_ANSI, output)
        self.assertIn("Run Comparison — A #100 attempt 1 (CI) → B #200 attempt 2 (CI)", output)
        self.assertIn("New (only in B) (1)", output)
        self.assertIn("Persisting (A and B) (2)", output)
        self.assertIn("Resolved (only in A) (1)", output)
        self.assertIn("[exact]", output)
        self.assertIn("[similar 92.3%]", output)
        self.assertIn("npm ERR! — npm ERR! missing script: build", output)
        self.assertIn("matched A fingerprint 2222222222222222", output)
        self.assertIn("file src/b.py:2", output)
        self.assertIn("fingerprint 4444444444444444", output)
        self.assertIn("Warning [job_logs]: log 9 missing", output)

    def test_empty_groups_show_none(self) -> None:
        comparison = RunComparison(
            run_a=ComparedRun(1, 1, "CI", "https://github.com/o/r/actions/runs/1"),
            run_b=ComparedRun(2, 1, "CI", "https://github.com/o/r/actions/runs/2"),
        )
        output = render_comparison(comparison, no_color=True)
        self.assertEqual(output.count("(none)"), 3)
        self.assertIn("New (only in B) (0)", output)
        self.assertIn("Persisting (A and B) (0)", output)
        self.assertIn("Resolved (only in A) (0)", output)

    def test_color_is_opt_in_through_flag(self) -> None:
        self.assertIn(_ANSI, render_comparison(self._comparison(), no_color=False))


if __name__ == "__main__":
    unittest.main()
