"""Tests for `ci-context gh run` command orchestration and conclusion handling."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import ANY, MagicMock, patch

import typer

from ci_context.cli.gh import run_command
from ci_context.models import (
    ErrorExtractionResult,
    FailureReport,
    JobLogCoverage,
    ReportWarning,
    WorkflowRunInfo,
)


def _make_run_info(conclusion: str | None, status: str = "completed") -> WorkflowRunInfo:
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
    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.check_rate_limit = MagicMock()
    return mock_client


def _make_mock_ctx() -> MagicMock:
    mock_ctx = MagicMock()
    mock_ctx.obj = {"verbose": False}
    return mock_ctx


def _report(
    run_info: WorkflowRunInfo,
    *,
    warnings: list[ReportWarning] | None = None,
    coverage: JobLogCoverage | None = None,
) -> FailureReport:
    return FailureReport(
        run=run_info,
        warnings=warnings or [],
        log_coverage=coverage,
    )


class TestRunCommandConclusionHandling(unittest.TestCase):
    """Verify conclusion gates and the shared report-assembly seam."""

    def _invoke(
        self,
        run_info: WorkflowRunInfo,
        *,
        force: bool = False,
        attempt: int | None = None,
        json_output: bool = False,
        report: FailureReport | None = None,
    ) -> tuple[MagicMock, MagicMock, MagicMock]:
        mock_console = MagicMock()
        mock_client = _make_mock_client()
        mock_assemble = MagicMock(return_value=report or _report(run_info))
        mock_get_run = MagicMock(return_value=run_info)
        mock_render = MagicMock(return_value="rendered")
        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
            patch("ci_context.cli.gh.get_run", mock_get_run),
            patch("ci_context.cli.gh.assemble_failure_report", mock_assemble),
            patch("ci_context.cli.gh.render_report", mock_render),
            patch("ci_context.cli.gh.render_json", return_value='{"ok": true}'),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch("ci_context.cli.gh.typer.echo"),
            patch("ci_context.cli.gh.console", mock_console),
        ):
            try:
                run_command(
                    ctx=_make_mock_ctx(),
                    run_id=12345,
                    repo=None,
                    attempt=attempt,
                    force=force,
                    no_history=False,
                    no_pr=False,
                    max_history=30,
                    error_lines=5,
                    json_output=json_output,
                    markdown_output=False,
                    comment=False,
                    no_color=False,
                    token=None,
                )
            except typer.Exit as exc:
                self._exit_code = exc.exit_code
            else:
                self._exit_code = None
        return mock_console, mock_assemble, mock_get_run

    def test_in_progress_prints_still_in_progress(self):
        console, assemble, _ = self._invoke(_make_run_info(None, "in_progress"))
        printed = str(console.print.call_args_list)
        self.assertIn("still in progress", printed)
        self.assertNotIn("concluded with", printed)
        self.assertEqual(self._exit_code, 0)
        assemble.assert_not_called()

    def test_success_prints_concluded_with_success(self):
        console, assemble, _ = self._invoke(_make_run_info("success"))
        printed = str(console.print.call_args_list)
        self.assertIn("concluded with 'success'", printed)
        self.assertEqual(self._exit_code, 0)
        assemble.assert_not_called()

    def test_cancelled_prints_concluded_with_cancelled(self):
        console, assemble, _ = self._invoke(_make_run_info("cancelled"))
        self.assertIn("concluded with 'cancelled'", str(console.print.call_args_list))
        self.assertEqual(self._exit_code, 0)
        assemble.assert_not_called()

    def test_failure_proceeds_to_assemble(self):
        _, assemble, _ = self._invoke(_make_run_info("failure"))
        assemble.assert_called_once()
        self.assertIsNone(self._exit_code)

    def test_timed_out_proceeds_to_assemble(self):
        _, assemble, _ = self._invoke(_make_run_info("timed_out"))
        assemble.assert_called_once()
        self.assertIsNone(self._exit_code)

    def test_startup_failure_proceeds_to_assemble(self):
        _, assemble, _ = self._invoke(_make_run_info("startup_failure"))
        assemble.assert_called_once()
        self.assertIsNone(self._exit_code)

    def test_in_progress_with_force_proceeds_to_assemble(self):
        _, assemble, _ = self._invoke(
            _make_run_info(None, "in_progress"), force=True
        )
        assemble.assert_called_once()

    def test_attempt_is_passed_to_get_run_and_assembler(self):
        _, assemble, get_run = self._invoke(_make_run_info("failure"), attempt=1)
        get_run.assert_called_once_with(ANY, "owner/repo", 12345, attempt=1)
        self.assertEqual(assemble.call_args.kwargs["requested_attempt"], 1)

    def test_non_positive_attempt_is_rejected_before_api_calls(self):
        mock_console = MagicMock()
        with (
            patch("ci_context.cli.gh.console", mock_console),
            patch("ci_context.cli.gh.resolve_token") as mock_token,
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
        mock_token.assert_not_called()

    def test_extraction_warning_is_forwarded_to_report_and_stderr(self):
        run_info = _make_run_info("failure")
        extraction = ErrorExtractionResult(
            coverage=JobLogCoverage(total_jobs=2, fetched_jobs=1, failed_job_ids=[2]),
            warnings=[ReportWarning(source="job_logs", message="missing log")],
        )
        report = _report(
            run_info, warnings=extraction.warnings, coverage=extraction.coverage
        )
        console, _, _ = self._invoke(run_info, json_output=True, report=report)
        self.assertIn(
            "Warning [job_logs]: missing log",
            str(console.print.call_args_list),
        )

    def test_markdown_and_json_together_is_a_usage_error_before_auth(self):
        console = MagicMock()
        with (
            patch("ci_context.cli.gh.console", console),
            patch("ci_context.cli.gh.resolve_token") as mock_token,
            self.assertRaises(typer.Exit) as raised,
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
                markdown_output=True,
                no_color=False,
                token=None,
            )
        self.assertEqual(raised.exception.exit_code, 2)
        self.assertIn("cannot be used together", str(console.print.call_args_list))
        mock_token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
