"""Tests for run-metadata cache integration in get_run (0.2.0 prerequisite)."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from ci_context.cache import db
from ci_context.github.runs import get_run
from ci_context.models import WorkflowRunInfo


def _run(
    run_id: int = 42,
    *,
    attempt: int = 1,
    status: str = "completed",
    conclusion: str | None = "failure",
) -> WorkflowRunInfo:
    return WorkflowRunInfo(
        id=run_id,
        status=status,
        conclusion=conclusion,
        workflow_name="CI",
        head_sha="abcdef1234567890",
        event="push",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        url=f"https://github.com/owner/repo/actions/runs/{run_id}",
        attempt=attempt,
        duration_seconds=42.0,
        workflow_path=".github/workflows/ci.yml",
    )


def _run_mock(**overrides: object) -> MagicMock:
    defaults: dict[str, object] = {
        "id": 42,
        "status": "completed",
        "conclusion": "failure",
        "name": "CI",
        "head_sha": "abcdef1234567890",
        "event": "push",
        "created_at": datetime(2026, 1, 1, 12, 0, 0),
        "html_url": "https://github.com/owner/repo/actions/runs/42",
        "run_attempt": 2,
        "run_started_at": datetime(2026, 1, 1, 10, 0, 0),
        "updated_at": datetime(2026, 1, 1, 11, 0, 0),
        "path": ".github/workflows/ci.yml",
    }
    defaults.update(overrides)
    run = MagicMock()
    for key, value in defaults.items():
        setattr(run, key, value)
    return run


class TestRunMetadataCacheIntegration(unittest.TestCase):
    def setUp(self) -> None:
        db.clear()

    def tearDown(self) -> None:
        db.clear()

    def test_latest_read_uses_highest_cached_attempt_without_api(self) -> None:
        db.store_run_metadata(42, "owner/repo", _run(attempt=1), attempt=1)
        db.store_run_metadata(42, "owner/repo", _run(attempt=2), attempt=2)
        client = MagicMock()

        result = get_run(client, "owner/repo", 42)

        self.assertEqual(result.attempt, 2)
        client.get_repo.assert_not_called()
        client.get.assert_not_called()

    def test_explicit_attempt_hit_does_not_fetch_then_fetch_is_cached(self) -> None:
        db.store_run_metadata(42, "owner/repo", _run(attempt=2), attempt=2)
        client = MagicMock()

        hit = get_run(client, "owner/repo", 42, attempt=2)
        self.assertEqual(hit.attempt, 2)
        client.get.assert_not_called()

        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "id": 42,
            "status": "completed",
            "conclusion": "failure",
            "name": "CI",
            "head_sha": "abcdef1234567890",
            "event": "push",
            "created_at": "2026-01-01T12:00:00Z",
            "html_url": "https://github.com/owner/repo/actions/runs/42",
            "run_attempt": 3,
            "run_started_at": "2026-01-01T10:00:00Z",
            "updated_at": "2026-01-01T11:00:00Z",
            "path": ".github/workflows/ci.yml",
        }
        client = MagicMock()
        client.get.return_value = response
        fetched = get_run(client, "owner/repo", 42, attempt=3)
        self.assertEqual(fetched.attempt, 3)
        client.get.assert_called_once()

        cached = db.get_run_metadata(42, "owner/repo", attempt=3)
        self.assertIsNotNone(cached)
        self.assertEqual(cached.attempt, 3)

    def test_latest_cache_miss_fetches_and_stores_completed_run(self) -> None:
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.return_value = _run_mock()

        result = get_run(client, "owner/repo", 42)

        self.assertEqual(result.attempt, 2)
        client.get_repo.return_value.get_workflow_run.assert_called_once_with(42)
        cached = db.get_run_metadata(42, "owner/repo")
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertEqual(cached.attempt, 2)
        client2 = MagicMock()
        second = get_run(client2, "owner/repo", 42)
        self.assertEqual(second.attempt, 2)
        client2.get_repo.assert_not_called()

    def test_in_progress_latest_run_is_not_cached(self) -> None:
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.return_value = _run_mock(
            status="in_progress", conclusion=None, run_attempt=1
        )
        result = get_run(client, "owner/repo", 42)
        self.assertEqual(result.status, "in_progress")
        self.assertIsNone(db.get_run_metadata(42, "owner/repo"))

    def test_cache_read_error_falls_back_to_api(self) -> None:
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.return_value = _run_mock()
        with patch(
            "ci_context.cache.db.get_run_metadata",
            side_effect=RuntimeError("cache is unavailable"),
        ):
            result = get_run(client, "owner/repo", 42)
        self.assertEqual(result.id, 42)
        client.get_repo.assert_called_once_with("owner/repo")

    def test_cache_write_error_does_not_break_the_report_data(self) -> None:
        client = MagicMock()
        client.get_repo.return_value.get_workflow_run.return_value = _run_mock()
        with patch(
            "ci_context.cache.db.store_run_metadata",
            side_effect=RuntimeError("disk is full"),
        ):
            result = get_run(client, "owner/repo", 42)
        self.assertEqual(result.id, 42)

    def test_schema_keys_run_metadata_by_attempt(self) -> None:
        with db.get_connection() as conn:
            columns = {
                row[1]: row for row in conn.execute("PRAGMA table_info(run_metadata)")
            }
        self.assertIn("attempt", columns)
        with db.get_connection() as conn:
            pk = [
                name
                for _position, name in sorted(
                    (row[5], row[1])
                    for row in conn.execute("PRAGMA table_info(run_metadata)")
                    if row[5] > 0
                )
            ]
        self.assertEqual(pk, ["run_id", "repo", "attempt"])

    def test_attempts_do_not_overwrite_each_other(self) -> None:
        db.store_run_metadata(42, "owner/repo", _run(attempt=1), attempt=1)
        db.store_run_metadata(42, "owner/repo", _run(attempt=2), attempt=2)
        cached_1 = db.get_run_metadata(42, "owner/repo", attempt=1)
        cached_2 = db.get_run_metadata(42, "owner/repo", attempt=2)
        assert cached_1 is not None
        assert cached_2 is not None
        self.assertEqual(cached_1.attempt, 1)
        self.assertEqual(cached_2.attempt, 2)

    def test_old_schema_is_rebuilt_with_attempt_column(self) -> None:
        import sqlite3

        path = db.cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        conn = sqlite3.connect(path)
        try:
            conn.executescript(
                """
                CREATE TABLE run_metadata (
                    run_id INTEGER NOT NULL,
                    repo TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, repo)
                );
                PRAGMA user_version = 2;
                """
            )
            conn.commit()
        finally:
            conn.close()
        with db.get_connection() as fresh:
            columns = {
                row[1] for row in fresh.execute("PRAGMA table_info(run_metadata)")
            }
        self.assertIn("attempt", columns)


if __name__ == "__main__":
    unittest.main()
