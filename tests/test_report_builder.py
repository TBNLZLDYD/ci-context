"""Tests for report assembly: job-log coverage and missing-data warnings."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from ci_context.github.jobs import JobInfo, LogFetchResult
from ci_context.models import ExtractedError
from ci_context.report_builder import extract_errors_from_jobs


def _job(job_id: int, name: str) -> JobInfo:
    return JobInfo(
        id=job_id,
        name=name,
        conclusion="failure",
        started_at=None,
        completed_at=None,
        steps=[],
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


if __name__ == "__main__":
    unittest.main()
