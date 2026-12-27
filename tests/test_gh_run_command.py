"""Tests for `ci-context gh run` command — conclusion handling."""

from __future__ import annotations

import contextlib
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import typer

from ci_context.cli.gh import run_command
from ci_context.models import (
    ErrorExtractionResult,
    JobLogCoverage,
    ReportWarning,
    WorkflowRunInfo,
)


def _make_run_info(conclusion: str | None, status: str = "completed") -> WorkflowRunInfo:
    """Create a WorkflowRunInfo with configurable conclusion."""
    return WorkflowRunInfo(
        id=12345,
        status=status,
        conclusion=conclusion,
        workflow_name="CI",
        head_sha="abc1234",
        event="push",
        created_at=datetime(2026, 1, 1),
        url="https://github.com/example/repo/actions/runs/12345",
        attempt=1,
        duration_seconds=60.0,
    )


def _make_mock_client() -> MagicMock:
    """Build a mock GitHubClient that works as a context manager."""
    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.check_rate_limit = MagicMock()
    return mock_client


def _make_mock_ctx() -> MagicMock:
    """Build a mock Typer Context with obj={"verbose": False}."""
    mock_ctx = MagicMock()
    mock_ctx.obj = {"verbose": False}
    return mock_ctx


class TestRunCommandConclusionHandling(unittest.TestCase):
    """Verify that run_command handles all conclusion values correctly."""

    def _invoke_run_command(
        self, run_info: WorkflowRunInfo, force: bool = False
    ) -> MagicMock:
        """
        Call run_command with all GitHub dependencies mocked out.

        Returns the mock console so callers can assert on print calls.
        Sets self._exit_code to the typer.Exit code (or None if no exit).
        """
        mock_console = MagicMock()
        mock_client = _make_mock_client()

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]),
            # Render seam: replaces the old _print_poc_report boundary; these
            # early-exit tests never reach it, but the patch target must exist.
            patch("ci_context.cli.gh.render_report"),
            patch("ci_context.cli.gh.console", mock_console),
        ):
            try:
                run_command(
                    ctx=_make_mock_ctx(),
                    run_id=12345,
                    repo=None,
                    attempt=None,
                    force=force,
                    no_history=False,
                    no_pr=False,
                    max_history=30,
                    error_lines=5,
                    json_output=False,
                    no_color=False,
                    token=None,
                )
            except typer.Exit as exc:
                self._exit_code = exc.exit_code
            else:
                self._exit_code = None

        return mock_console

    # ------------------------------------------------------------------
    # Test cases
    # ------------------------------------------------------------------

    def test_in_progress_prints_still_in_progress(self):
        """conclusion=None should print 'still in progress', not 'success'."""
        run_info = _make_run_info(conclusion=None, status="in_progress")
        console = self._invoke_run_command(run_info)

        printed = str(console.print.call_args_list)
        self.assertIn("still in progress", printed)
        self.assertNotIn("completed successfully", printed)
        self.assertNotIn("concluded with", printed)
        self.assertEqual(self._exit_code, 0)

    def test_success_prints_concluded_with_success(self):
        """conclusion='success' should print 'concluded with success'."""
        run_info = _make_run_info(conclusion="success")
        console = self._invoke_run_command(run_info)

        printed = str(console.print.call_args_list)
        self.assertIn("concluded with 'success'", printed)
        self.assertNotIn("still in progress", printed)
        self.assertEqual(self._exit_code, 0)

    def test_failure_proceeds_to_fetch_jobs(self):
        """conclusion='failure' should NOT exit early; should fetch failed jobs."""
        run_info = _make_run_info(conclusion="failure")

        mock_console = MagicMock()
        mock_client = _make_mock_client()

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]) as mock_jobs,
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=ErrorExtractionResult(),
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_report") as mock_report,
            patch("ci_context.cli.gh.console", mock_console),
            contextlib.suppress(typer.Exit),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=False,
                no_color=False,
                token=None,
            )

        mock_jobs.assert_called_once()
        mock_report.assert_called_once()

    def test_timed_out_proceeds_to_fetch_jobs(self):
        """conclusion='timed_out' should NOT exit early; should fetch failed jobs."""
        run_info = _make_run_info(conclusion="timed_out")

        mock_console = MagicMock()
        mock_client = _make_mock_client()

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]) as mock_jobs,
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=ErrorExtractionResult(),
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_report") as mock_report,
            patch("ci_context.cli.gh.console", mock_console),
            contextlib.suppress(typer.Exit),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=False,
                no_color=False,
                token=None,
            )

        mock_jobs.assert_called_once()
        mock_report.assert_called_once()

    def test_startup_failure_proceeds_to_fetch_jobs(self):
        """startup_failure is a real failure conclusion and must be analysed."""
        run_info = _make_run_info(conclusion="startup_failure")
        console = self._invoke_run_command(run_info)
        printed = str(console.print.call_args_list)
        self.assertNotIn("concluded with", printed)
        self.assertNotIn("still in progress", printed)
        self.assertIn("failed to start", printed)
        self.assertIsNone(self._exit_code)

    def test_cancelled_prints_concluded_with_cancelled(self):
        """conclusion='cancelled' should print 'concluded with cancelled'."""
        run_info = _make_run_info(conclusion="cancelled")
        console = self._invoke_run_command(run_info)

        printed = str(console.print.call_args_list)
        self.assertIn("concluded with 'cancelled'", printed)
        self.assertNotIn("still in progress", printed)
        self.assertEqual(self._exit_code, 0)

    def test_in_progress_with_force_proceeds_to_fetch_jobs(self):
        """--force with conclusion=None should skip the in-progress guard."""
        run_info = _make_run_info(conclusion=None, status="in_progress")

        mock_console = MagicMock()
        mock_client = _make_mock_client()

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]) as mock_jobs,
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=ErrorExtractionResult(),
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_report") as mock_report,
            patch("ci_context.cli.gh.console", mock_console),
            contextlib.suppress(typer.Exit),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=True,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=False,
                no_color=False,
                token=None,
            )

        mock_jobs.assert_called_once()
        mock_report.assert_called_once()

    def test_attempt_is_passed_to_get_run(self):
        """The CLI must let get_run decide from the requested attempt's own data."""
        run_info = _make_run_info(conclusion="failure")
        run_info.attempt = 1
        mock_console = MagicMock()
        mock_client = _make_mock_client()

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info) as mock_get_run,
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]),
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=ErrorExtractionResult(),
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_report") as mock_report,
            patch("ci_context.cli.gh.console", mock_console),
            contextlib.suppress(typer.Exit),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=1,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=False,
                no_color=False,
                token=None,
            )

        mock_get_run.assert_called_once_with(
            mock_client, "owner/repo", 12345, attempt=1
        )
        mock_report.assert_called_once()

    def test_non_positive_attempt_is_rejected_before_api_calls(self):
        mock_console = MagicMock()
        with (
            patch("ci_context.cli.gh.console", mock_console),
            self.assertRaises(typer.Exit) as ctx,
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=0,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=False,
                no_color=False,
                token=None,
            )
        self.assertEqual(ctx.exception.exit_code, 1)
        self.assertIn("at least 1", str(mock_console.print.call_args_list))

    def test_extraction_warning_is_forwarded_to_report_and_stderr(self):
        run_info = _make_run_info(conclusion="failure")
        extraction = ErrorExtractionResult(
            coverage=JobLogCoverage(
                total_jobs=2, fetched_jobs=1, failed_job_ids=[2]
            ),
            warnings=[ReportWarning(source="job_logs", message="missing log")],
        )
        mock_console = MagicMock()
        mock_client = _make_mock_client()
        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]),
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=extraction,
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_json") as mock_render,
            patch("ci_context.cli.gh.typer.echo"),
            patch("ci_context.cli.gh.console", mock_console),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=True,
                no_color=False,
                token=None,
            )

        report = mock_render.call_args.args[0]
        self.assertEqual(report.warnings, extraction.warnings)
        self.assertEqual(report.log_coverage, extraction.coverage)
        self.assertIn(
            "Warning [job_logs]: missing log",
            str(mock_console.print.call_args_list),
        )

    def test_failed_pr_lookup_does_not_claim_no_pr_exists(self):
        run_info = _make_run_info(conclusion="failure")
        run_info.event = "pull_request"
        mock_console = MagicMock()
        mock_client = _make_mock_client()

        def fake_find_pr(*args, **kwargs):
            kwargs["warnings"].append(
                ReportWarning(source="pr", message="rate limited (HTTP 429)")
            )
            return None

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", return_value=run_info),
            patch("ci_context.cli.gh.get_failed_jobs", return_value=[]),
            patch(
                "ci_context.cli.gh._extract_errors_from_jobs",
                return_value=ErrorExtractionResult(),
            ),
            patch("ci_context.cli.gh.get_commit_context", return_value=None),
            patch("ci_context.cli.gh.find_pr_number", side_effect=fake_find_pr),
            patch("ci_context.cli.gh._build_history", return_value=None),
            patch("ci_context.cli.gh.render_json"),
            patch("ci_context.cli.gh.typer.echo"),
            patch("ci_context.cli.gh.console", mock_console),
        ):
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=True,
                no_color=False,
                token=None,
            )

        printed = str(mock_console.print.call_args_list)
        self.assertNotIn("No PR found", printed)
        self.assertIn("rate limited", printed)


if __name__ == "__main__":
    unittest.main()
