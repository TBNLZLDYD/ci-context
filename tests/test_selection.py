"""Tests for deterministic automatic failure-run selection (REQ-1)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from ci_context.models import WorkflowRunInfo
from ci_context.selection import select_latest_failed_run


def _run(
    run_id: int,
    conclusion: str | None,
    *,
    minutes: int = 0,
    workflow: str = "CI",
    url: str | None = None,
) -> WorkflowRunInfo:
    created = datetime(2026, 1, 1, 12, 0, 0) + timedelta(minutes=minutes)
    return WorkflowRunInfo(
        id=run_id,
        status="completed" if conclusion is not None else "in_progress",
        conclusion=conclusion,
        workflow_name=workflow,
        head_sha="abc1234",
        event="push",
        created_at=created,
        url=url or f"https://github.com/owner/repo/actions/runs/{run_id}",
        attempt=1,
    )


class TestSelectLatestFailedRun(unittest.TestCase):
    def test_selects_newest_failure_regardless_of_input_order(self) -> None:
        runs = [
            _run(1, "failure", minutes=0),
            _run(3, "success", minutes=20),
            _run(2, "timed_out", minutes=10),
            _run(4, "startup_failure", minutes=30),
        ]
        result = select_latest_failed_run(runs)
        self.assertIsNotNone(result.selected)
        assert result.selected is not None
        self.assertEqual(result.selected.id, 4)
        self.assertEqual([candidate.id for candidate in result.candidates], [2, 1])

    def test_all_failure_conclusions_are_eligible(self) -> None:
        for conclusion in ("failure", "timed_out", "startup_failure"):
            with self.subTest(conclusion=conclusion):
                result = select_latest_failed_run([_run(1, conclusion)])
                self.assertIsNotNone(result.selected)

    def test_non_failures_are_ignored(self) -> None:
        for conclusion in ("success", "cancelled", "skipped", None):
            with self.subTest(conclusion=conclusion):
                result = select_latest_failed_run([_run(1, conclusion)])
                self.assertIsNone(result.selected)
                self.assertEqual(result.candidates, [])

    def test_ties_break_on_higher_run_id(self) -> None:
        result = select_latest_failed_run(
            [_run(100, "failure"), _run(200, "failure")]
        )
        assert result.selected is not None
        self.assertEqual(result.selected.id, 200)
        self.assertEqual([run.id for run in result.candidates], [100])

    def test_candidates_are_sorted_newest_first(self) -> None:
        runs = [
            _run(1, "failure", minutes=0),
            _run(3, "failure", minutes=30),
            _run(2, "failure", minutes=10),
        ]
        result = select_latest_failed_run(runs)
        assert result.selected is not None
        self.assertEqual(result.selected.id, 3)
        self.assertEqual([run.id for run in result.candidates], [2, 1])

    def test_empty_input_has_no_selection(self) -> None:
        result = select_latest_failed_run([])
        self.assertIsNone(result.selected)
        self.assertEqual(result.candidates, [])


if __name__ == "__main__":
    unittest.main()
