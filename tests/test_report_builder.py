"""Tests for report assembly: job-log coverage and missing-data warnings."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from github.GithubException import GithubException

from ci_context.analysis.fingerprint import compute_fingerprint
from ci_context.cache import db
from ci_context.github.jobs import JobInfo, LogFetchResult
from ci_context.models import (
    ErrorExtractionResult,
    ExtractedError,
    JobLogCoverage,
    PRInfo,
    ReportWarning,
    WorkflowRunInfo,
)
from ci_context.report_builder import (
    assemble_failure_report,
    cache_extraction_result,
    extract_errors_from_jobs,
    scan_recent_failed_runs,
)


def _job(job_id: int, name: str) -> JobInfo:
    return JobInfo(
        id=job_id,
        name=name,
        conclusion="failure",
        started_at=None,
        completed_at=None,
        steps=[],
    )


def _run(run_id: int = 1, *, attempt: int = 1, event: str = "push") -> WorkflowRunInfo:
    return WorkflowRunInfo(
        id=run_id,
        status="completed",
        conclusion="failure",
        workflow_name="CI",
        head_sha="abc1234",
        event=event,
        created_at=datetime(2026, 1, 1),
        url=f"https://github.com/owner/repo/actions/runs/{run_id}",
        attempt=attempt,
        workflow_path=".github/workflows/ci.yml",
    )


class TestExtractErrorsFromJobs(unittest.TestCase):
    def test_missing_log_surfaces_warning_and_coverage(self) -> None:
        """A partial log set must never look like a clean run."""
        error = ExtractedError(error_type="Python Traceback", message="boom")
        with (
            patch(
                "ci_context.report_builder.fetch_job_log_result",
                side_effect=[
                    LogFetchResult("some log"),
                    LogFetchResult(None, "permission denied or rate limited (HTTP 403)"),
                ],
            ),
            patch("ci_context.report_builder.extract_errors", return_value=[error]),
            patch("ci_context.report_builder.normalize_to_text", side_effect=lambda s: s),
        ):
            result = extract_errors_from_jobs(
                MagicMock(), "owner/repo", [_job(1, "build"), _job(2, "test")]
            )

        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.coverage.total_jobs, 2)
        self.assertEqual(result.coverage.fetched_jobs, 1)
        self.assertEqual(result.coverage.failed_job_ids, [2])
        self.assertEqual(len(result.warnings), 1)
        warning = result.warnings[0]
        self.assertEqual(warning.source, "job_logs")
        self.assertIn("HTTP 403", warning.message)
        self.assertIn("test", warning.message)


class TestAssembleFailureReport(unittest.TestCase):
    def _base_patches(self, extraction: ErrorExtractionResult | None = None):
        return (
            patch("ci_context.report_builder.get_failed_jobs", return_value=[]),
            patch(
                "ci_context.report_builder.extract_errors_from_jobs",
                return_value=extraction or ErrorExtractionResult(),
            ),
            patch("ci_context.report_builder.get_commit_context", return_value=None),
            patch("ci_context.report_builder.build_history", return_value=None),
        )

    def test_startup_failure_without_jobs_explains_missing_logs(self) -> None:
        run = _run()
        run.conclusion = "startup_failure"
        p1, p2, p3, p4 = self._base_patches()
        with p1, p2, p3, p4:
            report = assemble_failure_report(MagicMock(), "owner/repo", run)
        self.assertTrue(any(w.source == "workflow" for w in report.warnings))
        self.assertIn("failed to start", report.warnings[0].message)

    def test_requested_attempt_and_skip_flags_flow_to_collaborators(self) -> None:
        run = _run(event="pull_request")
        p1, p2, p3, p4 = self._base_patches()
        with (
            p1 as mock_jobs,
            p2,
            p3,
            p4 as mock_history,
            patch("ci_context.report_builder.find_pr_number") as mock_pr,
        ):
            report = assemble_failure_report(
                MagicMock(),
                "owner/repo",
                run,
                requested_attempt=2,
                no_pr=True,
                no_history=True,
                max_history=7,
            )
        self.assertEqual(mock_jobs.call_args.kwargs["attempt"], 2)
        mock_pr.assert_not_called()
        mock_history.assert_not_called()
        self.assertIsNone(report.pr)
        self.assertIsNone(report.history)

    def test_pr_event_resolves_context(self) -> None:
        run = _run(event="pull_request")
        p1, p2, p3, p4 = self._base_patches()
        pr = PRInfo(number=7, title="Fix", author="a", status="open", review_state="pending")
        with (
            p1,
            p2,
            p3,
            p4,
            patch("ci_context.report_builder.find_pr_number", return_value=7) as mock_find,
            patch("ci_context.report_builder.get_pr_context", return_value=pr) as mock_get,
        ):
            report = assemble_failure_report(MagicMock(), "owner/repo", run)
        self.assertIs(report.pr, pr)
        mock_find.assert_called_once()
        mock_get.assert_called_once()

    def test_failed_pr_lookup_keeps_warning_and_never_claims_no_pr(self) -> None:
        run = _run(event="pull_request")
        p1, p2, p3, p4 = self._base_patches()

        def fake_find_pr(*args, **kwargs):
            kwargs["warnings"].append(
                ReportWarning(source="pr", message="rate limited (HTTP 429)")
            )
            return None

        with p1, p2, p3, p4, patch(
            "ci_context.report_builder.find_pr_number", side_effect=fake_find_pr
        ):
            report = assemble_failure_report(MagicMock(), "owner/repo", run)
        self.assertIsNone(report.pr)
        self.assertTrue(any("rate limited" in w.message for w in report.warnings))

    def test_extraction_coverage_and_warnings_are_preserved(self) -> None:
        run = _run()
        extraction = ErrorExtractionResult(
            coverage=JobLogCoverage(total_jobs=2, fetched_jobs=1, failed_job_ids=[9]),
            warnings=[ReportWarning(source="job_logs", message="missing log")],
        )
        p1, p2, p3, p4 = self._base_patches(extraction)
        with p1, p2, p3, p4:
            report = assemble_failure_report(MagicMock(), "owner/repo", run)
        self.assertEqual(report.log_coverage, extraction.coverage)
        self.assertEqual(report.warnings, extraction.warnings)


class TestScanRecentFailedRuns(unittest.TestCase):
    def setUp(self) -> None:
        db.clear()
        self.error = ExtractedError(
            error_type="Python Traceback", message="ValueError: boom"
        )

    def tearDown(self) -> None:
        db.clear()

    def _mock_successful_scan(self):
        return (
            patch(
                "ci_context.report_builder.list_workflow_runs",
                return_value=[_run(1), _run(2), _run(3)],
            ),
            patch("ci_context.report_builder.get_commit_message", return_value="commit"),
            patch(
                "ci_context.report_builder.get_failed_jobs",
                return_value=[_job(10, "test")],
            ),
            patch(
                "ci_context.report_builder.fetch_job_log_result",
                return_value=LogFetchResult("ValueError: boom"),
            ),
            patch(
                "ci_context.report_builder.extract_errors",
                return_value=[self.error],
            ),
            patch(
                "ci_context.report_builder.normalize_to_text",
                side_effect=lambda text: text,
            ),
        )

    def test_limit_caps_scanned_failures_and_skips_success(self) -> None:
        p_list, p_commit, p_jobs, p_log, p_extract, p_norm = self._mock_successful_scan()
        progress: list[str] = []
        with (
            p_list as mock_list,
            p_commit,
            p_jobs as mock_jobs,
            p_log,
            p_extract,
            p_norm,
        ):
            warnings = scan_recent_failed_runs(
                MagicMock(),
                "owner/repo",
                1,
                workflow_file="ci.yml",
                progress=progress.append,
            )
        self.assertEqual(warnings, [])
        self.assertEqual(mock_list.call_args.kwargs["workflow_id"], "ci.yml")
        mock_jobs.assert_called_once()
        report = db.aggregate_patterns("owner/repo", workflow_file="ci.yml")
        self.assertEqual(report.coverage.complete_scans, 1)
        self.assertEqual(report.patterns[0].latest_run_id, 1)
        self.assertTrue(any("Scanning run 1" in line for line in progress))

    def test_complete_scan_is_reused_without_refetching(self) -> None:
        run = _run(1)
        db.store_fingerprints(
            1,
            "owner/repo",
            "commit",
            "2026-01-01T00:00:00Z",
            {compute_fingerprint(self.error): ("Python Traceback", "valueerror: boom")},
            attempt=1,
            workflow_file="ci.yml",
            complete=True,
        )
        progress: list[str] = []
        with (
            patch(
                "ci_context.report_builder.list_workflow_runs",
                return_value=[run],
            ),
            patch("ci_context.report_builder._scan_run_and_cache") as mock_scan,
        ):
            warnings = scan_recent_failed_runs(
                MagicMock(),
                "owner/repo",
                1,
                workflow_file="ci.yml",
                progress=progress.append,
            )
        self.assertEqual(warnings, [])
        mock_scan.assert_not_called()
        self.assertTrue(any("cached" in line for line in progress))

    def test_partial_scan_is_retried_and_not_aggregated(self) -> None:
        with (
            patch(
                "ci_context.report_builder.list_workflow_runs",
                return_value=[_run(1)],
            ),
            patch("ci_context.report_builder.get_commit_message", return_value="commit"),
            patch(
                "ci_context.report_builder.get_failed_jobs",
                return_value=[_job(10, "test")],
            ),
            patch(
                "ci_context.report_builder.fetch_job_log_result",
                side_effect=[
                    LogFetchResult(None, "permission denied or rate limited (HTTP 403)"),
                    LogFetchResult("ValueError: boom"),
                ],
            ),
            patch(
                "ci_context.report_builder.extract_errors",
                return_value=[self.error],
            ),
            patch(
                "ci_context.report_builder.normalize_to_text",
                side_effect=lambda text: text,
            ),
        ):
            first_progress: list[str] = []
            first_warnings = scan_recent_failed_runs(
                MagicMock(),
                "owner/repo",
                1,
                workflow_file="ci.yml",
                progress=first_progress.append,
            )
            after_first = db.aggregate_patterns("owner/repo", workflow_file="ci.yml")
            self.assertEqual(after_first.patterns, [])
            self.assertEqual(after_first.coverage.complete_scans, 0)
            self.assertEqual(db.get_complete_scan_keys("owner/repo"), set())
            second_warnings = scan_recent_failed_runs(
                MagicMock(), "owner/repo", 1, workflow_file="ci.yml"
            )
        self.assertTrue(any("job log(s) could not be read" in w.message for w in first_warnings))
        self.assertTrue(any("partial; will retry" in line for line in first_progress))
        self.assertEqual(second_warnings, [])
        after_second = db.aggregate_patterns("owner/repo", workflow_file="ci.yml")
        self.assertEqual(len(after_second.patterns), 1)
        self.assertEqual(after_second.coverage.complete_scans, 1)

    def test_one_failed_run_does_not_discard_successful_scans(self) -> None:
        with (
            patch(
                "ci_context.report_builder.list_workflow_runs",
                return_value=[_run(1), _run(2)],
            ),
            patch(
                "ci_context.report_builder.get_commit_message",
                side_effect=[GithubException(500, {"message": "server error"}), "commit"],
            ),
            patch(
                "ci_context.report_builder.get_failed_jobs",
                return_value=[_job(10, "test")],
            ),
            patch(
                "ci_context.report_builder.fetch_job_log_result",
                return_value=LogFetchResult("ValueError: boom"),
            ),
            patch(
                "ci_context.report_builder.extract_errors",
                return_value=[self.error],
            ),
            patch(
                "ci_context.report_builder.normalize_to_text",
                side_effect=lambda text: text,
            ),
        ):
            warnings = scan_recent_failed_runs(
                MagicMock(), "owner/repo", 2, workflow_file="ci.yml"
            )
        self.assertTrue(any("Scan failed for run 1" in w.message for w in warnings))
        report = db.aggregate_patterns("owner/repo")
        self.assertEqual(len(report.patterns), 1)
        self.assertEqual(report.patterns[0].latest_run_id, 2)

    def test_rate_limit_stops_further_scans(self) -> None:
        with (
            patch(
                "ci_context.report_builder.list_workflow_runs",
                return_value=[_run(1), _run(2)],
            ),
            patch(
                "ci_context.report_builder.get_commit_message",
                side_effect=GithubException(403, {"message": "rate limit"}),
            ) as mock_commit,
        ):
            warnings = scan_recent_failed_runs(
                MagicMock(), "owner/repo", 2, workflow_file="ci.yml"
            )
        mock_commit.assert_called_once()
        self.assertTrue(any("Stopped active scanning" in w.message for w in warnings))

    def test_no_failed_runs_in_window_is_a_warning(self) -> None:
        with patch(
            "ci_context.report_builder.list_workflow_runs",
            return_value=[_run(1)],
        ) as mock_list:
            runs = [_run(1)]
            runs[0].conclusion = "success"
            mock_list.return_value = runs
            warnings = scan_recent_failed_runs(
                MagicMock(), "owner/repo", 3, workflow_file="ci.yml"
            )
        self.assertEqual(len(warnings), 1)
        self.assertIn("No failed runs", warnings[0].message)
        self.assertIn("ci.yml", warnings[0].message)


class TestCacheExtractionResult(unittest.TestCase):
    def setUp(self) -> None:
        db.clear()

    def tearDown(self) -> None:
        db.clear()

    def test_complete_extraction_is_aggregated(self) -> None:
        error = ExtractedError(
            error_type="Go panic", message="runtime error: index out of range"
        )
        extraction = ErrorExtractionResult(
            errors=[error],
            coverage=JobLogCoverage(total_jobs=1, fetched_jobs=1, failed_job_ids=[]),
        )
        with patch("ci_context.report_builder.get_commit_message", return_value="commit"):
            cache_extraction_result(
                MagicMock(), "owner/repo", _run(5), extraction
            )
        report = db.aggregate_patterns("owner/repo")
        self.assertEqual(len(report.patterns), 1)
        self.assertEqual(report.patterns[0].latest_run_id, 5)

    def test_partial_extraction_is_stored_but_not_aggregated(self) -> None:
        extraction = ErrorExtractionResult(
            errors=[
                ExtractedError(error_type="Go panic", message="runtime error: boom")
            ],
            coverage=JobLogCoverage(total_jobs=2, fetched_jobs=1, failed_job_ids=[9]),
        )
        with patch("ci_context.report_builder.get_commit_message", return_value="commit"):
            cache_extraction_result(
                MagicMock(), "owner/repo", _run(5), extraction
            )
        report = db.aggregate_patterns("owner/repo")
        self.assertEqual(report.patterns, [])
        self.assertEqual(report.coverage.complete_scans, 0)


if __name__ == "__main__":
    unittest.main()
