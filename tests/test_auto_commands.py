"""CLI tests for `gh last` and `gh pr` auto-selection (REQ-1)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from ci_context.cli.main import app
from ci_context.github.exceptions import AuthError, PRNotFoundError
from ci_context.models import FailureReport, WorkflowRunInfo


def _run(
    run_id: int,
    conclusion: str,
    *,
    minutes: int = 0,
    workflow: str = "CI",
) -> WorkflowRunInfo:
    created = datetime(2026, 1, 1, 12, 0, 0) + timedelta(minutes=minutes)
    return WorkflowRunInfo(
        id=run_id,
        status="completed",
        conclusion=conclusion,
        workflow_name=workflow,
        head_sha="currenthead",
        event="pull_request",
        created_at=created,
        url=f"https://github.com/owner/repo/actions/runs/{run_id}",
        attempt=1,
    )


def _client() -> MagicMock:
    client = MagicMock()
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=False)
    return client


class _SelectionCommandCase(unittest.TestCase):
    def _invoke_last(
        self,
        runs: list[WorkflowRunInfo],
        args: list[str] | None = None,
        *,
        auth_error: bool = False,
        list_error: Exception | None = None,
    ):
        client = _client()
        runner = CliRunner()

        def report_side_effect(_client, _repo, run, **_kwargs):
            return FailureReport(run=run)

        with (
            patch(
                "ci_context.cli.gh.resolve_token",
                side_effect=AuthError("no token") if auth_error else None,
                return_value=None if auth_error else "fake-token",
            ),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=client),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch(
                "ci_context.cli.gh.list_workflow_runs",
                side_effect=list_error,
                return_value=runs,
            ) as mock_list,
            patch(
                "ci_context.cli.gh.assemble_failure_report",
                side_effect=report_side_effect,
            ) as mock_assemble,
        ):
            result = runner.invoke(app, ["gh", "last", *(args or [])])
        return result, mock_list, mock_assemble, client

    def _invoke_pr(
        self,
        runs: list[WorkflowRunInfo],
        args: list[str] | None = None,
        *,
        head_sha: str = "currenthead",
        pr_error: Exception | None = None,
    ):
        client = _client()
        runner = CliRunner()

        def report_side_effect(_client, _repo, run, **_kwargs):
            return FailureReport(run=run)

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=client),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch(
                "ci_context.cli.gh.get_pr_head_sha",
                side_effect=pr_error,
                return_value=head_sha,
            ) as mock_head,
            patch(
                "ci_context.cli.gh.list_workflow_runs",
                return_value=runs,
            ) as mock_list,
            patch(
                "ci_context.cli.gh.assemble_failure_report",
                side_effect=report_side_effect,
            ) as mock_assemble,
        ):
            result = runner.invoke(app, ["gh", "pr", *(args or ["123"])])
        return result, mock_list, mock_assemble, mock_head


class TestLastCommand(_SelectionCommandCase):
    def test_selects_newest_failure_and_json_is_stdout_only(self) -> None:
        runs = [
            _run(30, "success", minutes=30),
            _run(20, "timed_out", minutes=20, workflow="Slow CI"),
            _run(10, "failure", minutes=10, workflow="Old CI"),
        ]
        result, _, assemble, _ = self._invoke_last(runs, ["--json"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["run"]["id"], 20)
        self.assertEqual(assemble.call_count, 1)
        self.assertIn("10", result.stderr)
        self.assertIn("Old CI", result.stderr)
        self.assertIn("candidate", result.stderr.lower())
        self.assertNotIn("Old CI", result.stdout)
        self.assertNotIn("gh", result.stdout.replace("github", ""))

    def test_no_failures_terminal_exits_zero_and_prints_only_stderr(self) -> None:
        result, _, assemble, _ = self._invoke_last([_run(1, "success")])
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("No failed workflow runs", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        assemble.assert_not_called()

    def test_no_failures_json_is_valid_and_has_status(self) -> None:
        result, _, assemble, _ = self._invoke_last(
            [_run(1, "success")], ["--json"]
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "no_failed_run")
        self.assertIn("No failed workflow runs", payload["message"])
        self.assertNotIn("No failed workflow runs", result.stdout.replace(payload["message"], ""))
        assemble.assert_not_called()

    def test_workflow_filter_is_passed_to_listing(self) -> None:
        result, mock_list, _, _ = self._invoke_last(
            [_run(1, "failure")], ["--workflow", "ci.yml", "--json"]
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(mock_list.call_args.kwargs["workflow_id"], "ci.yml")
        self.assertEqual(mock_list.call_args.kwargs["count"], 100)

    def test_analysis_flags_are_forwarded(self) -> None:
        result, _, assemble, _ = self._invoke_last(
            [_run(1, "failure")],
            ["--no-history", "--no-pr", "--max-history", "7", "--json"],
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        kwargs = assemble.call_args.kwargs
        self.assertTrue(kwargs["no_history"])
        self.assertTrue(kwargs["no_pr"])
        self.assertEqual(kwargs["max_history"], 7)

    def test_auth_error_exits_one(self) -> None:
        result, _, _, _ = self._invoke_last([], auth_error=True)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("Error", result.stderr)

    def test_api_error_exits_one_without_traceback(self) -> None:
        result, _, _, _ = self._invoke_last([], list_error=RuntimeError("api down"))
        self.assertEqual(result.exit_code, 1)
        self.assertIn("api down", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_disabling_color_flag_is_accepted(self) -> None:
        result, _, _, _ = self._invoke_last(
            [_run(1, "failure")], ["--json", "--no-color", "--error-lines", "2"]
        )
        self.assertEqual(result.exit_code, 0, result.stderr)


class TestPrCommand(_SelectionCommandCase):
    def test_current_head_is_resolved_and_used_as_api_filter(self) -> None:
        runs = [_run(50, "failure", workflow="PR Checks")]
        result, mock_list, _, mock_head = self._invoke_pr(
            runs, ["123", "--workflow", "pr.yml", "--json"], head_sha="newhead"
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        mock_head.assert_called_once()
        self.assertEqual(mock_list.call_args.kwargs["head_sha"], "newhead")
        self.assertEqual(mock_list.call_args.kwargs["workflow_id"], "pr.yml")
        self.assertEqual(json.loads(result.stdout)["run"]["id"], 50)

    def test_multiple_candidates_pick_latest_and_warn_on_stderr(self) -> None:
        runs = [
            _run(60, "timed_out", minutes=60, workflow="Newest"),
            _run(50, "failure", minutes=50, workflow="Older"),
        ]
        result, _, _, _ = self._invoke_pr(runs, ["123", "--json"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["run"]["id"], 60)
        self.assertIn("50", result.stderr)
        self.assertIn("Older", result.stderr)
        self.assertIn("candidate", result.stderr.lower())

    def test_no_failure_on_current_head_does_not_fall_back(self) -> None:
        result, _, assemble, _ = self._invoke_pr([], ["123"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        normalized_stderr = " ".join(result.stderr.split())
        self.assertIn("not falling back to older commits", normalized_stderr)
        self.assertIn("current head", normalized_stderr)
        assemble.assert_not_called()

    def test_no_failure_json_has_machine_readable_status(self) -> None:
        result, _, _, _ = self._invoke_pr([], ["123", "--json"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "no_failed_run")
        self.assertIn("not falling back", payload["message"])

    def test_missing_pr_is_an_error(self) -> None:
        result, _, _, _ = self._invoke_pr(
            [], ["999"], pr_error=PRNotFoundError(999, "owner/repo")
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Pull request #999 not found", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_pr_number_exits_before_auth(self) -> None:
        with (
            patch("ci_context.cli.gh.resolve_token") as mock_token,
            patch("ci_context.cli.gh.console") as mock_console,
        ):
            result = CliRunner().invoke(app, ["gh", "pr", "0"])
        self.assertEqual(result.exit_code, 1)
        mock_token.assert_not_called()
        self.assertTrue(mock_console.print.called)

    def test_markdown_and_json_conflict_is_usage_error_before_auth(self) -> None:
        with patch("ci_context.cli.gh.resolve_token") as mock_token:
            result = CliRunner().invoke(
                app, ["gh", "pr", "123", "--markdown", "--json"]
            )
        self.assertEqual(result.exit_code, 2)
        mock_token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
