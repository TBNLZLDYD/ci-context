"""Tests for run-to-run error comparison rules (REQ-2)."""

from __future__ import annotations

import unittest
from datetime import datetime

from ci_context.analysis.comparison import build_run_comparison, compare_error_lists
from ci_context.analysis.fingerprint import compute_fingerprint
from ci_context.models import ExtractedError, WorkflowRunInfo


def _error(message: str, error_type: str = "Generic error") -> ExtractedError:
    return ExtractedError(error_type=error_type, message=message)


def _run(run_id: int, attempt: int = 1) -> WorkflowRunInfo:
    return WorkflowRunInfo(
        id=run_id,
        status="completed",
        conclusion="failure",
        workflow_name="CI",
        head_sha="abc1234",
        event="push",
        created_at=datetime(2026, 1, 1),
        url=f"https://github.com/o/r/actions/runs/{run_id}",
        attempt=attempt,
    )


class TestCompareErrorLists(unittest.TestCase):
    def test_exact_fingerprint_persists(self) -> None:
        error = _error("database connection refused")
        result = compare_error_lists([error], [error])
        self.assertEqual(result.new, [])
        self.assertEqual(result.resolved, [])
        self.assertEqual(len(result.persisting), 1)
        self.assertEqual(result.persisting[0].match_type, "exact")
        self.assertEqual(result.persisting[0].similarity, 1.0)

    def test_new_and_resolved_are_derived_from_sides(self) -> None:
        a = _error("alpha failure")
        b = _error("beta failure")
        result = compare_error_lists([a], [b])
        self.assertEqual([entry.message for entry in result.new], ["beta failure"])
        self.assertEqual([entry.message for entry in result.resolved], ["alpha failure"])
        self.assertEqual(result.persisting, [])

    def test_similar_message_same_type_persists_as_similar(self) -> None:
        a = _error("database connection to primary refused after retries")
        b = _error("database connection to primary refused after retry")
        # Sanity: normalized values are distinct, so this is not exact.
        self.assertNotEqual(compute_fingerprint(a), compute_fingerprint(b))
        result = compare_error_lists([a], [b])
        self.assertEqual(result.new, [])
        self.assertEqual(result.resolved, [])
        self.assertEqual(len(result.persisting), 1)
        self.assertEqual(result.persisting[0].match_type, "similar")
        self.assertGreater(result.persisting[0].similarity, 0.8)
        self.assertLess(result.persisting[0].similarity, 1.0)

    def test_similar_requires_same_error_type(self) -> None:
        a = _error("database connection refused", "Type A")
        b = _error("database connection refused", "Type B")
        result = compare_error_lists([a], [b])
        self.assertEqual(len(result.new), 1)
        self.assertEqual(len(result.resolved), 1)
        self.assertEqual(result.persisting, [])

    def test_unrelated_messages_same_type_are_not_similar(self) -> None:
        a = _error("unable to resolve host registry.internal")
        b = _error("unexpected end of JSON input")
        result = compare_error_lists([a], [b])
        self.assertEqual(len(result.new), 1)
        self.assertEqual(len(result.resolved), 1)
        self.assertEqual(result.persisting, [])

    def test_exact_match_takes_priority_over_similar_pairing(self) -> None:
        exact = _error("boom 1")
        # "boom 1" and "boom 2" normalize to the same fingerprint, so use a
        # separate exact match to prove exact pairing is done before similarity.
        other = _error("connection refused after timeout")
        other_similar = _error("connection refused after timeouts")
        result = compare_error_lists([exact, other], [exact, other_similar])
        pairs = {entry.match_type: entry for entry in result.persisting}
        self.assertIn("exact", pairs)
        self.assertIn("similar", pairs)
        self.assertEqual(result.persisting[0].match_type, "exact")

    def test_duplicate_fingerprints_are_counted_once_per_side(self) -> None:
        first = _error("failed at line 10")
        second = _error("failed at line 20")
        self.assertEqual(compute_fingerprint(first), compute_fingerprint(second))
        result = compare_error_lists([first, second], [second])
        self.assertEqual(len(result.persisting), 1)
        self.assertEqual(result.new, [])
        self.assertEqual(result.resolved, [])

    def test_result_keeps_extractor_order_for_new_and_resolved(self) -> None:
        result = compare_error_lists(
            [_error("old one"), _error("old two")],
            [_error("new one"), _error("new two")],
        )
        self.assertEqual(
            [entry.message for entry in result.new], ["new one", "new two"]
        )
        self.assertEqual(
            [entry.message for entry in result.resolved], ["old one", "old two"]
        )

    def test_persisting_output_carries_both_sides_and_details(self) -> None:
        a = ExtractedError(
            error_type="Python Traceback",
            message="ValueError: bad int",
            file_location="src/a.py:1",
            confidence="high",
            step_name="test",
        )
        b = ExtractedError(
            error_type="Python Traceback",
            message="ValueError: bad int",
            file_location="src/b.py:2",
            confidence="high",
            step_name="unit",
        )
        result = compare_error_lists([a], [b])
        entry = result.persisting[0]
        self.assertEqual(entry.a.file_location, "src/a.py:1")
        self.assertEqual(entry.b.step_name, "unit")
        self.assertEqual(entry.a.fingerprint, entry.b.fingerprint)

    def test_deterministic_pairing_prefers_highest_similarity(self) -> None:
        a1 = _error("abcdefghijklmnopqrstuvwxy")
        a2 = _error("abcdefghijklmnopqrstuvwxz")
        b = _error("abcdefghijklmnopqrstuvwxx")
        result1 = compare_error_lists([a1, a2], [b])
        result2 = compare_error_lists([a1, a2], [b])
        self.assertEqual(
            [entry.a.message for entry in result1.persisting],
            [entry.a.message for entry in result2.persisting],
        )
        self.assertEqual(len(result1.persisting), 1)
        self.assertEqual(len(result1.new), 0)


class TestBuildRunComparison(unittest.TestCase):
    def test_attaches_both_run_identities(self) -> None:
        result = build_run_comparison(
            _run(100, attempt=1),
            [_error("stays")],
            _run(200, attempt=2),
            [_error("stays"), _error("appears")],
        )
        self.assertEqual(result.run_a.id, 100)
        self.assertEqual(result.run_a.attempt, 1)
        self.assertEqual(result.run_b.id, 200)
        self.assertEqual(result.run_b.attempt, 2)
        self.assertEqual([entry.message for entry in result.new], ["appears"])
        self.assertEqual(
            [entry.b.message for entry in result.persisting], ["stays"]
        )
        self.assertEqual(result.warnings, [])


if __name__ == "__main__":
    unittest.main()
