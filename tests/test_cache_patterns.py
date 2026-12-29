"""Tests for cache-only pattern aggregation and coverage (REQ-2 / FR-2.1-2.4)."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from ci_context.analysis.fingerprint import compute_fingerprint, normalize_error_message
from ci_context.cache import db
from ci_context.models import ExtractedError

REPO = "owner/repo"
_NOW = datetime.now(UTC).replace(microsecond=0)


def _error(message: str, error_type: str = "Python Traceback") -> ExtractedError:
    return ExtractedError(error_type=error_type, message=message)


def _iso(days_ago: float) -> str:
    value = _NOW - timedelta(days=days_ago)
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _entries(*errors: ExtractedError) -> dict[str, tuple[str, str]]:
    return {
        compute_fingerprint(error): (
            error.error_type,
            normalize_error_message(error),
        )
        for error in errors
    }


class CacheCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        env = {"LOCALAPPDATA": self._tmp.name, "XDG_CACHE_HOME": self._tmp.name}
        self._env = patch.dict(os.environ, env)
        self._env.start()
        db.clear()

    def tearDown(self) -> None:
        db.clear()
        self._env.stop()
        self._tmp.cleanup()

    def _store(
        self,
        run_id: int,
        attempt: int,
        entries: dict[str, tuple[str, str]],
        *,
        timestamp: str,
        workflow: str = "ci.yml",
        repo: str = REPO,
        complete: bool = True,
    ) -> None:
        db.store_fingerprints(
            run_id,
            repo,
            "commit message",
            timestamp,
            entries,
            attempt=attempt,
            workflow_file=workflow,
            complete=complete,
            failed_job_ids=() if complete else (7,),
        )


class TestAggregatePatterns(CacheCase):
    def test_attempts_count_separately_and_runs_are_distinct(self) -> None:
        error = _error("ValueError: boom")
        entries = _entries(error)
        self._store(1, 1, entries, timestamp=_iso(3))
        self._store(1, 2, entries, timestamp=_iso(2))
        self._store(2, 1, entries, timestamp=_iso(1))

        report = db.aggregate_patterns(REPO)

        self.assertEqual(report.coverage.complete_scans, 3)
        self.assertEqual(len(report.patterns), 1)
        pattern = report.patterns[0]
        self.assertEqual(pattern.occurrence_count, 3)
        self.assertEqual(pattern.run_count, 2)
        self.assertEqual(pattern.latest_run_id, 2)
        self.assertEqual(pattern.first_seen, _iso(3))
        self.assertEqual(pattern.last_seen, _iso(1))
        self.assertEqual(pattern.error_type, "Python Traceback")
        self.assertEqual(pattern.normalized_message, "valueerror: boom")
        self.assertEqual(pattern.fingerprint, compute_fingerprint(error))
        self.assertEqual(report.message, "")

    def test_sort_by_occurrence_then_most_recent(self) -> None:
        pattern_a = _error("alpha")
        pattern_b = _error("beta")
        pattern_c = _error("gamma")
        self._store(1, 1, _entries(pattern_a), timestamp=_iso(3))
        self._store(1, 2, _entries(pattern_a), timestamp=_iso(5))
        self._store(2, 1, _entries(pattern_b), timestamp=_iso(2))
        self._store(2, 2, _entries(pattern_b), timestamp=_iso(1))
        self._store(3, 1, _entries(pattern_c), timestamp=_iso(0))
        self._store(4, 1, _entries(pattern_c), timestamp=_iso(0))
        self._store(5, 1, _entries(pattern_c), timestamp=_iso(4))

        report = db.aggregate_patterns(REPO)
        # C has 3 occurrences. B and A tie at 2, so B's newer last_seen wins.
        self.assertEqual(
            [pattern.normalized_message for pattern in report.patterns],
            ["gamma", "beta", "alpha"],
        )

    def test_repo_and_workflow_filters_scope_everything(self) -> None:
        self._store(1, 1, _entries(_error("ci error")), timestamp=_iso(1), workflow="ci.yml")
        self._store(
            2, 1, _entries(_error("deploy error")), timestamp=_iso(1), workflow="deploy.yml"
        )
        self._store(
            3,
            1,
            _entries(_error("other repo")),
            timestamp=_iso(1),
            repo="other/repo",
        )

        report = db.aggregate_patterns(REPO)
        self.assertEqual(
            {p.normalized_message for p in report.patterns},
            {"ci error", "deploy error"},
        )
        self.assertEqual(report.coverage.complete_scans, 2)

        filtered = db.aggregate_patterns(REPO, workflow_file="ci.yml")
        self.assertEqual(
            [p.normalized_message for p in filtered.patterns], ["ci error"]
        )
        self.assertEqual(filtered.coverage.complete_scans, 1)
        self.assertEqual(filtered.workflow, "ci.yml")

    def test_partial_scan_is_not_aggregated_or_covered(self) -> None:
        self._store(1, 1, _entries(_error("complete")), timestamp=_iso(1))
        self._store(2, 1, _entries(_error("partial")), timestamp=_iso(1), complete=False)

        report = db.aggregate_patterns(REPO)
        self.assertEqual(
            [p.normalized_message for p in report.patterns], ["complete"]
        )
        self.assertEqual(report.coverage.complete_scans, 1)
        self.assertEqual(report.coverage.occurrence_time_start, _iso(1))

    def test_expired_scan_is_excluded_by_cache_ttl(self) -> None:
        self._store(1, 1, _entries(_error("old")), timestamp=_iso(1))
        with db.get_connection() as conn, conn:
            conn.execute(
                "UPDATE history_scans SET scanned_at = datetime('now', '-8 days')"
            )

        report = db.aggregate_patterns(REPO)
        self.assertEqual(report.patterns, [])
        self.assertEqual(report.coverage.complete_scans, 0)
        self.assertIn("No complete cached scans", report.message)

    def test_since_limits_occurrences_and_coverage_window(self) -> None:
        old = _error("old failure")
        recent = _error("recent failure")
        self._store(1, 1, _entries(old), timestamp=_iso(10))
        self._store(2, 1, _entries(recent), timestamp=_iso(1))

        report = db.aggregate_patterns(REPO, since="7d")
        self.assertEqual(
            [p.normalized_message for p in report.patterns], ["recent failure"]
        )
        self.assertEqual(report.since, "7d")
        self.assertEqual(report.coverage.complete_scans, 2)
        self.assertEqual(report.coverage.occurrence_time_start, _iso(1))
        self.assertEqual(report.coverage.occurrence_time_end, _iso(1))

        all_time = db.aggregate_patterns(REPO)
        self.assertEqual(len(all_time.patterns), 2)

    def test_since_window_with_no_errors_explains_scope_without_claiming_none_exist(self) -> None:
        self._store(1, 1, _entries(_error("old failure")), timestamp=_iso(10))
        report = db.aggregate_patterns(REPO, since="7d")
        self.assertEqual(report.patterns, [])
        self.assertEqual(report.coverage.complete_scans, 1)
        self.assertIn("1 complete cached scan(s)", report.message)
        self.assertIn("not proof", report.message)
        self.assertNotIn("no recurring errors", report.message.lower())

    def test_zero_error_complete_scan_still_counts_for_coverage(self) -> None:
        self._store(1, 1, {}, timestamp=_iso(1))
        self._store(2, 1, _entries(_error("boom")), timestamp=_iso(1))

        report = db.aggregate_patterns(REPO)
        self.assertEqual(report.coverage.complete_scans, 2)
        self.assertEqual(len(report.patterns), 1)

    def test_empty_window_message_gives_next_steps(self) -> None:
        report = db.aggregate_patterns(REPO)
        self.assertEqual(report.coverage.complete_scans, 0)
        self.assertIn("gh patterns --scan", report.message)
        self.assertIn("gh run <run-id>", report.message)
        self.assertNotIn("no recurring errors", report.message.lower())

    def test_latest_run_is_by_occurrence_time_not_highest_run_id(self) -> None:
        error = _error("boom")
        self._store(100, 1, _entries(error), timestamp=_iso(2))
        self._store(50, 1, _entries(error), timestamp=_iso(1))
        report = db.aggregate_patterns(REPO)
        self.assertEqual(report.patterns[0].latest_run_id, 50)

    def test_coverage_timestamps_are_iso_utc(self) -> None:
        self._store(1, 1, _entries(_error("boom")), timestamp=_iso(1))
        coverage = db.aggregate_patterns(REPO).coverage
        assert coverage.scan_time_start is not None
        assert coverage.scan_time_end is not None
        self.assertTrue(coverage.scan_time_start.endswith("Z"))
        self.assertIn("T", coverage.scan_time_start)
        self.assertEqual(coverage.occurrence_time_start, _iso(1))
        self.assertTrue(coverage.occurrence_time_end is not None)
        self.assertTrue(coverage.occurrence_time_end.endswith("Z"))

    def test_newer_run_after_cached_scan_is_seen_after_rescan(self) -> None:
        error = _error("boom")
        self._store(1, 1, _entries(error), timestamp=_iso(1))
        self.assertEqual(db.aggregate_patterns(REPO).patterns[0].latest_run_id, 1)
        self._store(2, 1, _entries(error), timestamp=_iso(0))
        pattern = db.aggregate_patterns(REPO).patterns[0]
        self.assertEqual(pattern.latest_run_id, 2)
        self.assertEqual(pattern.occurrence_count, 2)


class TestParseSinceDays(unittest.TestCase):
    def test_valid_day_windows(self) -> None:
        self.assertEqual(db.parse_since_days("7d"), 7)
        self.assertEqual(db.parse_since_days(" 14d "), 14)
        self.assertEqual(db.parse_since_days("3650d"), 3650)

    def test_invalid_windows(self) -> None:
        for value in ("", "7", "0d", "-1d", "7h", "7w", "abc", "3651d", "1.5d"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                db.parse_since_days(value)


if __name__ == "__main__":
    unittest.main()
