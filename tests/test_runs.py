"""Tests for workflow-run data fetching (runs.py)."""

import unittest
from datetime import datetime
from unittest.mock import MagicMock

import httpx
from github.GithubException import GithubException

from ci_context.github.exceptions import AttemptNotFoundError, RunNotFoundError
from ci_context.github.runs import get_run, list_workflow_runs
from ci_context.models import WorkflowRunInfo


def _make_run_mock(**overrides: object) -> MagicMock:
    """Build a PyGithub WorkflowRun stand-in with fixed attributes."""
    defaults: dict[str, object] = {
        "id": 12345,
        "status": "completed",
        "conclusion": "failure",
        "name": "CI Pipeline",
        "head_sha": "0123456789abcdef",
        "event": "push",
        "created_at": datetime(2026, 1, 1, 12, 0, 0),
        "html_url": "https://github.com/owner/repo/actions/runs/12345",
        "run_attempt": 2,
        "run_started_at": datetime(2026, 1, 1, 10, 0, 0),
        "updated_at": datetime(2026, 1, 1, 11, 30, 0),
        "path": ".github/workflows/ci.yml",
    }
    defaults.update(overrides)
    run = MagicMock()
    for key, value in defaults.items():
        setattr(run, key, value)
    return run


class TestGetRun(unittest.TestCase):
    """Test get_run field mapping, fallbacks, and error conversion."""

    def _make_client_with_run(self, run: MagicMock) -> MagicMock:
        """Return a mock client whose get_workflow_run yields the given run."""
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.return_value = run
        return client

    def test_maps_all_fields(self):
        """Every WorkflowRun attribute must map onto WorkflowRunInfo unchanged."""
        client = self._make_client_with_run(_make_run_mock())
        result = get_run(client, "owner/repo", 12345)
        self.assertIsInstance(result, WorkflowRunInfo)
        self.assertEqual(result.id, 12345)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.conclusion, "failure")
        self.assertEqual(result.workflow_name, "CI Pipeline")
        self.assertEqual(result.head_sha, "0123456789abcdef")
        self.assertEqual(result.event, "push")
        self.assertEqual(result.created_at, datetime(2026, 1, 1, 12, 0, 0))
        self.assertEqual(result.url, "https://github.com/owner/repo/actions/runs/12345")
        self.assertEqual(result.attempt, 2)
        self.assertEqual(result.workflow_path, ".github/workflows/ci.yml")
        # The client must have been asked for the right repo and run id.
        client.get_repo.assert_called_once_with("owner/repo")
        client.get_repo.return_value.get_workflow_run.assert_called_once_with(12345)

    def test_duration_from_updated_minus_started(self):
        """duration_seconds must be the delta between updated_at and run_started_at."""
        client = self._make_client_with_run(_make_run_mock())
        result = get_run(client, "owner/repo", 12345)
        # 10:00 -> 11:30 = 5400 seconds.
        self.assertEqual(result.duration_seconds, 5400.0)

    def test_duration_none_when_timestamps_missing(self):
        """A run that never completed must yield duration_seconds=None, not crash."""
        client = self._make_client_with_run(
            _make_run_mock(run_started_at=None, updated_at=None)
        )
        result = get_run(client, "owner/repo", 12345)
        self.assertIsNone(result.duration_seconds)

    def test_missing_optional_fields_fall_back(self):
        """None status/name/event/attempt must fall back to documented defaults."""
        client = self._make_client_with_run(
            _make_run_mock(status=None, name=None, event=None, run_attempt=None)
        )
        result = get_run(client, "owner/repo", 12345)
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.workflow_name, "Unknown")
        self.assertEqual(result.event, "unknown")
        self.assertEqual(result.attempt, 1)

    def test_missing_created_at_falls_back_to_now(self):
        """None created_at must degrade to a real datetime (datetime.now())."""
        client = self._make_client_with_run(_make_run_mock(created_at=None))
        result = get_run(client, "owner/repo", 12345)
        self.assertIsInstance(result.created_at, datetime)

    def test_missing_head_sha_and_url_fall_back_to_empty(self):
        """None head_sha/html_url must degrade to empty strings, not crash."""
        client = self._make_client_with_run(_make_run_mock(head_sha=None, html_url=None))
        result = get_run(client, "owner/repo", 12345)
        self.assertEqual(result.head_sha, "")
        self.assertEqual(result.url, "")

    def test_get_workflow_run_not_found_404_raises_run_not_found(self):
        """A 404 from get_workflow_run must surface as RunNotFoundError."""
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.side_effect = GithubException(
            404, {"message": "Not Found"}
        )
        with self.assertRaises(RunNotFoundError) as ctx:
            get_run(client, "owner/repo", 99999)
        # The exception chain must preserve the underlying cause for debugging.
        self.assertIsInstance(ctx.exception.__cause__, GithubException)

    def test_get_workflow_run_transient_error_propagates_unchanged(self):
        """Non-404 GithubException (auth/rate-limit) must NOT be relabeled as run-not-found."""
        # A real GithubException (not RuntimeError) is essential: only the 404
        # branch is guarded, and a non-GithubException would pass even if the
        # except were broadened back to `except Exception`. Locking the contract
        # with 401 ensures 401/429 stay visible instead of masquerading as
        # "run not found".
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.side_effect = GithubException(
            401, {"message": "Bad credentials"}
        )
        with self.assertRaises(GithubException):
            get_run(client, "owner/repo", 99999)

    def test_get_repo_error_propagates_unchanged(self):
        """get_repo failures are repo-level and must NOT be converted to RunNotFoundError."""
        client = MagicMock()
        client.get_repo.side_effect = RuntimeError("repo fetch failed")
        with self.assertRaises(RuntimeError):
            get_run(client, "owner/repo", 12345)

    def test_get_run_for_specific_attempt_uses_attempt_endpoint(self):
        """--attempt must fetch that attempt's metadata, not latest via PyGithub."""
        client = MagicMock()
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "id": 12345,
            "status": "completed",
            "conclusion": "failure",
            "name": "CI Pipeline",
            "head_sha": "0123456789abcdef",
            "event": "push",
            "created_at": "2026-01-01T12:00:00Z",
            "html_url": "https://github.com/owner/repo/actions/runs/12345",
            "run_attempt": 1,
            "run_started_at": "2026-01-01T10:00:00Z",
            "updated_at": "2026-01-01T11:30:00Z",
            "path": ".github/workflows/ci.yml",
        }
        client.get.return_value = response

        result = get_run(client, "owner/repo", 12345, attempt=1)

        self.assertEqual(result.id, 12345)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.conclusion, "failure")
        self.assertEqual(result.attempt, 1)
        self.assertEqual(result.duration_seconds, 5400.0)
        self.assertEqual(result.workflow_path, ".github/workflows/ci.yml")
        self.assertEqual(result.created_at.year, 2026)
        client.get.assert_called_once_with(
            "/repos/owner/repo/actions/runs/12345/attempts/1"
        )
        client.get_repo.assert_not_called()

    def test_get_run_for_missing_attempt_raises_attempt_not_found(self):
        """A 404 on the attempt endpoint must not be reported as latest run."""
        client = MagicMock()
        response = MagicMock()
        response.status_code = 404
        client.get.return_value = response
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=MagicMock(), response=response
        )

        with self.assertRaises(AttemptNotFoundError) as ctx:
            get_run(client, "owner/repo", 12345, attempt=9)
        self.assertEqual(ctx.exception.attempt, 9)
        self.assertIsInstance(ctx.exception.__cause__, httpx.HTTPStatusError)

    def test_get_run_attempt_404_with_missing_run_raises_run_not_found(self):
        """The attempt 404 must not hide that the run itself does not exist."""
        client = MagicMock()
        response = MagicMock()
        response.status_code = 404
        client.get.return_value = response
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=MagicMock(), response=response
        )
        client.get_repo.return_value.get_workflow_run.side_effect = GithubException(
            404, {"message": "Not Found"}
        )

        with self.assertRaises(RunNotFoundError):
            get_run(client, "owner/repo", 12345, attempt=1)

    def test_get_run_for_attempt_propagates_non_404_error(self):
        """Auth/rate-limit errors on the attempt endpoint stay visible."""
        client = MagicMock()
        response = MagicMock()
        response.status_code = 429
        client.get.return_value = response
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Rate limited", request=MagicMock(), response=response
        )

        with self.assertRaises(httpx.HTTPStatusError):
            get_run(client, "owner/repo", 12345, attempt=1)

    def test_get_run_for_attempt_rejects_zero(self):
        client = MagicMock()
        with self.assertRaises(ValueError):
            get_run(client, "owner/repo", 12345, attempt=0)
        client.get.assert_not_called()


class TestListWorkflowRuns(unittest.TestCase):
    """Test list_workflow_runs workflow scoping, truncation and count clamping."""

    def _make_client_with_runs(
        self, runs: list[MagicMock]
    ) -> tuple[MagicMock, MagicMock]:
        """Return a client whose repo yields the given runs via every listing path."""
        client = MagicMock()
        repo = client.get_repo.return_value
        repo.get_workflow_runs.return_value = runs
        repo.get_workflow.return_value.get_runs.return_value = runs
        return client, repo

    def test_none_workflow_id_uses_repo_wide_listing(self):
        """workflow_id=None must call repo.get_workflow_runs() and NOT scope to a workflow."""
        runs = [_make_run_mock(id=1), _make_run_mock(id=2)]
        client, repo = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id=None, count=2)
        repo.get_workflow_runs.assert_called_once_with()
        repo.get_workflow.assert_not_called()
        self.assertEqual([r.id for r in result], [1, 2])
        self.assertIsInstance(result[0], WorkflowRunInfo)

    def test_int_workflow_id_scopes_to_workflow_by_id(self):
        """An int workflow_id must route through repo.get_workflow(id).get_runs()."""
        runs = [_make_run_mock(id=1), _make_run_mock(id=2)]
        client, repo = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id=42, count=2)
        repo.get_workflow.assert_called_once_with(42)
        repo.get_workflow.return_value.get_runs.assert_called_once_with()
        repo.get_workflow_runs.assert_not_called()
        self.assertEqual([r.id for r in result], [1, 2])

    def test_str_workflow_id_scopes_to_workflow_by_name(self):
        """A str workflow_id must route through repo.get_workflow(name).get_runs()."""
        runs = [_make_run_mock(id=1)]
        client, repo = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id="ci.yml", count=1)
        repo.get_workflow.assert_called_once_with("ci.yml")
        self.assertEqual([r.id for r in result], [1])

    def test_count_truncates_result_list(self):
        """count must cap the returned list at that many entries."""
        runs = [_make_run_mock(id=i) for i in range(1, 6)]
        client, _ = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id=None, count=2)
        self.assertEqual([r.id for r in result], [1, 2])

    def test_count_zero_returns_empty(self):
        """count=0 must return an empty list (islice stops immediately)."""
        runs = [_make_run_mock(id=1)]
        client, _ = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id=None, count=0)
        self.assertEqual(result, [])

    def test_negative_count_clamped_to_empty(self):
        """A negative count must be clamped to 0 and return an empty list."""
        runs = [_make_run_mock(id=1)]
        client, _ = self._make_client_with_runs(runs)
        result = list_workflow_runs(client, "owner/repo", workflow_id=None, count=-5)
        self.assertEqual(result, [])

if __name__ == "__main__":
    unittest.main()
