"""CLI tests for `gh patterns` and `gh compare` (REQ-2)."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from ci_context.analysis.fingerprint import compute_fingerprint, normalize_error_message
from ci_context.cache import db
from ci_context.cli.main import app
from ci_context.models import (
    ErrorExtractionResult,
    ExtractedError,
    JobLogCoverage,
    PatternCoverage,
    PatternReport,
    ReportWarning,
    WorkflowRunInfo,
)


def _run(run_id: int, attempt: int = 1) -> WorkflowRunInfo:
    return WorkflowRunInfo(
        id=run_id,
        status="completed",
        conclusion="failure",
        workflow_name="CI",
        head_sha="abc1234",
        event="push",
        created_at=datetime(2026, 1, 1),
        url=f"https://github.com/owner/repo/actions/runs/{run_id}",
        attempt=attempt,
    )


def _client() -> MagicMock:
    client = MagicMock()
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=False)
    return client


def _store_error(
    run_id: int,
    error: ExtractedError,
    *,
    attempt: int = 1,
    workflow: str = "ci.yml",
    days_ago: int = 0,
) -> None:
    timestamp = (datetime.now(UTC) - timedelta(days=days_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    db.store_fingerprints(
        run_id,
        "owner/repo",
        "commit",
        timestamp,
        {
            compute_fingerprint(error): (
                error.error_type,
                normalize_error_message(error),
            )
        },
        attempt=attempt,
        workflow_file=workflow,
        complete=True,
    )


class TestPatternsCommand(unittest.TestCase):
    def setUp(self) -> None:
        db.clear()

    def tearDown(self) -> None:
        db.clear()

    def test_pure_cache_mode_never_needs_token_or_client(self) -> None:
        error = ExtractedError(error_type="Python Traceback", message="ValueError: boom")
        _store_error(42, error, workflow="ci.yml")
        with (
            patch(
                "ci_context.cli.gh.resolve_token",
                side_effect=AssertionError("cache view must not resolve a token"),
            ) as mock_token,
            patch(
                "ci_context.cli.gh.GitHubClient",
                side_effect=AssertionError("cache view must not build a client"),
            ),
        ):
            result = CliRunner().invoke(
                app,
                ["gh", "patterns", "--repo", "owner/repo", "--json"],
            )
        self.assertEqual(result.exit_code, 0, result.stderr)
        mock_token.assert_not_called()
        payload = json.loads(result.stdout)
        self.assertEqual(payload["coverage"]["complete_scans"], 1)
        self.assertEqual(payload["patterns"][0]["occurrence_count"], 1)
        self.assertEqual(payload["patterns"][0]["latest_run_id"], 42)
        self.assertEqual(payload["filters"], {"workflow": None, "since": None})
        self.assertEqual(result.stdout.lstrip()[:1], "{")

    def test_workflow_filter_is_reflected_in_output_and_coverage(self) -> None:
        _store_error(
            1,
            ExtractedError(error_type="Python Traceback", message="ci boom"),
            workflow="ci.yml",
        )
        _store_error(
            2,
            ExtractedError(error_type="Python Traceback", message="deploy boom"),
            workflow="deploy.yml",
        )
        result = CliRunner().invoke(
            app,
            [
                "gh",
                "patterns",
                "--repo",
                "owner/repo",
                "--workflow",
                "ci.yml",
                "--json",
            ],
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["filters"]["workflow"], "ci.yml")
        self.assertEqual(payload["coverage"]["complete_scans"], 1)
        self.assertEqual(
            [pattern["normalized_message"] for pattern in payload["patterns"]],
            ["ci boom"],
        )

    def test_since_filter_and_coverage_in_json(self) -> None:
        _store_error(
            1,
            ExtractedError(error_type="Python Traceback", message="old boom"),
            days_ago=10,
        )
        _store_error(
            2,
            ExtractedError(error_type="Python Traceback", message="recent boom"),
            days_ago=1,
        )
        result = CliRunner().invoke(
            app,
            [
                "gh",
                "patterns",
                "--repo",
                "owner/repo",
                "--since",
                "7d",
                "--json",
            ],
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["filters"]["since"], "7d")
        self.assertEqual(
            [pattern["normalized_message"] for pattern in payload["patterns"]],
            ["recent boom"],
        )
        self.assertEqual(payload["coverage"]["complete_scans"], 2)

    def test_empty_cache_terminal_output_explains_coverage_not_no_recurring(self) -> None:
        result = CliRunner().invoke(
            app,
            ["gh", "patterns", "--repo", "owner/repo", "--no-color"],
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIn("Coverage: 0 complete cached scan(s)", result.stdout)
        self.assertIn("No complete cached scans", result.stdout)
        self.assertIn("--scan", result.stdout)
        self.assertNotIn("No recurring errors", result.stdout)

    def test_invalid_since_is_a_usage_error_without_auth(self) -> None:
        with patch("ci_context.cli.gh.resolve_token") as mock_token:
            result = CliRunner().invoke(
                app,
                ["gh", "patterns", "--repo", "owner/repo", "--since", "7h"],
            )
        self.assertEqual(result.exit_code, 2)
        self.assertIn("--since", result.stderr)
        mock_token.assert_not_called()

    def test_scan_flag_defaults_to_ten_and_warns_only_on_stderr(self) -> None:
        client = _client()
        fake_report = PatternReport(
            repo="owner/repo",
            workflow="ci.yml",
            since=None,
            coverage=PatternCoverage(complete_scans=1),
        )
        warning = ReportWarning(source="scan", message="partial failure warning")

        def fake_scan(*args, **kwargs):
            kwargs["progress"]("[1/1] Scanning run 1...")
            return [warning]

        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=client),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch(
                "ci_context.cli.gh.scan_recent_failed_runs",
                side_effect=fake_scan,
            ) as mock_scan,
            patch(
                "ci_context.cli.gh.aggregate_patterns", return_value=fake_report
            ) as mock_aggregate,
        ):
            result = CliRunner().invoke(
                app,
                [
                    "gh",
                    "patterns",
                    "--repo",
                    "owner/repo",
                    "--workflow",
                    "ci.yml",
                    "--scan",
                    "--json",
                ],
            )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(mock_scan.call_args.args[2], 10)
        self.assertEqual(mock_scan.call_args.kwargs["workflow_file"], "ci.yml")
        mock_aggregate.assert_called_once_with(
            "owner/repo", workflow_file="ci.yml", since=None
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["repo"], "owner/repo")
        self.assertIn("Scanning run 1", result.stderr)
        self.assertIn("partial failure warning", result.stderr)
        self.assertNotIn("Scanning run 1", result.stdout)
        self.assertNotIn("partial failure warning", result.stdout)

    def test_scan_explicit_count_is_forwarded(self) -> None:
        client = _client()
        fake_report = PatternReport(
            repo="owner/repo",
            workflow=None,
            since=None,
            coverage=PatternCoverage(complete_scans=0),
        )
        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.GitHubClient", return_value=client),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch(
                "ci_context.cli.gh.scan_recent_failed_runs", return_value=[]
            ) as mock_scan,
            patch("ci_context.cli.gh.aggregate_patterns", return_value=fake_report),
        ):
            result = CliRunner().invoke(
                app,
                [
                    "gh",
                    "patterns",
                    "--repo",
                    "owner/repo",
                    "--scan",
                    "20",
                    "--json",
                ],
            )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(mock_scan.call_args.args[2], 20)

    def test_invalid_scan_counts_are_rejected_before_auth(self) -> None:
        for args, expected in (
            (["--scan", "0"], "between 1 and 100"),
            (["--scan", "101"], "between 1 and 100"),
            (["20"], "must follow --scan"),
        ):
            with self.subTest(args=args), patch("ci_context.cli.gh.resolve_token") as mock:
                result = CliRunner().invoke(
                    app, ["gh", "patterns", "--repo", "owner/repo", *args]
                )
            self.assertEqual(result.exit_code, 2)
            self.assertIn(expected, result.stderr)
            mock.assert_not_called()

    def test_scan_requires_authentication(self) -> None:
        with patch(
            "ci_context.cli.gh.resolve_token",
            side_effect=__import__(
                "ci_context.github.exceptions", fromlist=["AuthError"]
            ).AuthError("no token"),
        ):
            result = CliRunner().invoke(
                app,
                ["gh", "patterns", "--repo", "owner/repo", "--scan"],
            )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Error", result.stderr)


class TestCompareCommand(unittest.TestCase):
    def _invoke(
        self,
        args: list[str] | None = None,
        *,
        errors_a: list[ExtractedError] | None = None,
        errors_b: list[ExtractedError] | None = None,
        extraction_warnings: list[ReportWarning] | None = None,
        run_error: Exception | None = None,
    ):
        a = ExtractedError(error_type="Python Traceback", message="ValueError: alpha")
        b = ExtractedError(error_type="Python Traceback", message="ValueError: beta")
        shared = ExtractedError(
            error_type="Python Traceback", message="ValueError: shared failure"
        )
        errors_a = errors_a if errors_a is not None else [a, shared]
        errors_b = errors_b if errors_b is not None else [b, shared]
        client = _client()
        warnings = extraction_warnings or []
        extraction_a = ErrorExtractionResult(
            errors=errors_a,
            coverage=JobLogCoverage(total_jobs=1, fetched_jobs=1, failed_job_ids=[]),
            warnings=warnings,
        )
        extraction_b = ErrorExtractionResult(
            errors=errors_b,
            coverage=JobLogCoverage(total_jobs=1, fetched_jobs=1, failed_job_ids=[]),
        )
        with (
            patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
            patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
            patch("ci_context.cli.gh.GitHubClient", return_value=client),
            patch("ci_context.cli.gh._apply_config_patterns"),
            patch(
                "ci_context.cli.gh.get_run",
                side_effect=run_error if run_error else [_run(101), _run(202)],
            ) as mock_get_run,
            patch(
                "ci_context.cli.gh.get_failed_jobs", return_value=[]
            ) as mock_jobs,
            patch(
                "ci_context.cli.gh.extract_errors_from_jobs",
                side_effect=[extraction_a, extraction_b],
            ) as mock_extract,
            patch("ci_context.cli.gh.cache_extraction_result") as mock_cache,
        ):
            result = CliRunner().invoke(
                app, ["gh", "compare", "101", "202", *(args or ["--json"])]
            )
        return result, mock_get_run, mock_jobs, mock_extract, mock_cache

    def test_json_groups_and_stdout_discipline(self) -> None:
        result, _, _, _, _ = self._invoke()
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["run_a"]["id"], 101)
        self.assertEqual(payload["run_b"]["id"], 202)
        self.assertEqual(
            [entry["message"] for entry in payload["new"]], ["ValueError: beta"]
        )
        self.assertEqual(
            [entry["message"] for entry in payload["resolved"]],
            ["ValueError: alpha"],
        )
        self.assertEqual(len(payload["persisting"]), 1)
        self.assertEqual(payload["persisting"][0]["match_type"], "exact")
        self.assertEqual(result.stdout.lstrip()[:1], "{")

    def test_attempt_flags_affect_metadata_jobs_and_cache(self) -> None:
        result, mock_get_run, mock_jobs, _mock_extract, mock_cache = self._invoke(
            ["--attempt-a", "2", "--attempt-b", "3", "--json"]
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(mock_get_run.call_args_list[0].kwargs["attempt"], 2)
        self.assertEqual(mock_get_run.call_args_list[1].kwargs["attempt"], 3)
        self.assertEqual(mock_jobs.call_args_list[0].kwargs["attempt"], 2)
        self.assertEqual(mock_jobs.call_args_list[1].kwargs["attempt"], 3)
        # Cache writeback receives the metadata for the exact requested attempts.
        self.assertEqual(mock_cache.call_args_list[0].args[2].id, 101)
        self.assertEqual(mock_cache.call_args_list[1].args[2].id, 202)

    def test_default_compares_latest_attempts(self) -> None:
        result, mock_get_run, mock_jobs, _, _ = self._invoke()
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIsNone(mock_get_run.call_args_list[0].kwargs["attempt"])
        self.assertIsNone(mock_get_run.call_args_list[1].kwargs["attempt"])
        self.assertIsNone(mock_jobs.call_args_list[0].kwargs["attempt"])
        self.assertIsNone(mock_jobs.call_args_list[1].kwargs["attempt"])

    def test_extraction_warnings_stay_visible(self) -> None:
        result, _, _, _, _ = self._invoke(
            extraction_warnings=[
                ReportWarning(source="job_logs", message="log 7 missing")
            ]
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(any("Run A: log 7 missing" in w["message"] for w in payload["warnings"]))
        self.assertIn("log 7 missing", result.stderr)

    def test_invalid_attempt_is_rejected_before_auth(self) -> None:
        for args in (["--attempt-a", "0"], ["--attempt-b", "0"]):
            with self.subTest(args=args), patch(
                "ci_context.cli.gh.resolve_token"
            ) as mock_token:
                result = CliRunner().invoke(
                    app, ["gh", "compare", "1", "2", *args]
                )
            self.assertEqual(result.exit_code, 1)
            mock_token.assert_not_called()

    def test_api_error_exits_one_without_traceback(self) -> None:
        result, _, _, _, _ = self._invoke(run_error=RuntimeError("api down"))
        self.assertEqual(result.exit_code, 1)
        self.assertIn("api down", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
