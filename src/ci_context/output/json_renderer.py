"""JSON renderer — produce machine-readable JSON output."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from ci_context.analysis.fingerprint import compute_fingerprint
from ci_context.models import (
    ChangedFile,
    CommitInfo,
    CompareError,
    ExtractedError,
    FailureReport,
    HistoryReport,
    JobLogCoverage,
    OfflineReport,
    PatternMatch,
    PatternReport,
    PRInfo,
    ReportWarning,
    ReviewComment,
    RunComparison,
    WorkflowRunInfo,
)

# strftime drops tzinfo, so an aware non-UTC value would be relabeled "Z" at the
# wrong instant if formatted directly — normalize to UTC before formatting.
_CREATED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _serialize_created_at(dt: datetime) -> str:
    """Serialize created_at to a UTC "Z" string regardless of tz flavor."""
    # PyGithub yields tz-aware UTC; runs.py may fall back to a naive local
    # datetime.now(). Normalize aware values to UTC; naive values are treated
    # as UTC by documented assumption.
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime(_CREATED_AT_FORMAT)


def _run_to_dict(run: WorkflowRunInfo) -> dict[str, object]:
    # Serialize explicitly rather than via asdict() so the naive UTC datetime
    # becomes an ISO-8601 string with "Z" instead of a non-JSON-serializable
    # datetime object.
    return {
        "id": run.id,
        "status": run.status,
        "conclusion": run.conclusion,
        "workflow_name": run.workflow_name,
        "head_sha": run.head_sha,
        "event": run.event,
        "created_at": _serialize_created_at(run.created_at),
        "url": run.url,
        "attempt": run.attempt,
        "duration_seconds": run.duration_seconds,
        "workflow_path": run.workflow_path,
    }


def _changed_file_to_dict(file: ChangedFile) -> dict[str, object]:
    return {
        "path": file.path,
        "additions": file.additions,
        "deletions": file.deletions,
    }


def _commit_to_dict(commit: CommitInfo) -> dict[str, object]:
    # Empty changed_files list maps to [] naturally; no None handling needed
    # because every field of CommitInfo is non-optional.
    return {
        "sha": commit.sha,
        "message": commit.message,
        "author": commit.author,
        "changed_files": [_changed_file_to_dict(f) for f in commit.changed_files],
    }


def _review_comment_to_dict(comment: ReviewComment) -> dict[str, object]:
    return {
        "author": comment.author,
        "body": comment.body,
        "created_at": comment.created_at,
    }


def _pr_to_dict(pr: PRInfo) -> dict[str, object]:
    return {
        "number": pr.number,
        "title": pr.title,
        "author": pr.author,
        "status": pr.status,
        "review_state": pr.review_state,
        "latest_reviews": [_review_comment_to_dict(c) for c in pr.latest_reviews],
        "body_snippet": pr.body_snippet,
    }


def _pattern_match_to_dict(match: PatternMatch) -> dict[str, object]:
    return {
        "fingerprint": match.fingerprint,
        "match_type": match.match_type,
        "occurrence_count": match.occurrence_count,
        "first_seen": match.first_seen,
        "last_seen": match.last_seen,
        "related_runs": match.related_runs,
        "commit_pattern_hint": match.commit_pattern_hint,
    }


def _history_to_dict(history: HistoryReport) -> dict[str, object]:
    return {
        "total_runs_analyzed": history.total_runs_analyzed,
        "failure_rate": history.failure_rate,
        "recent_failure_rate": history.recent_failure_rate,
        "trend": history.trend,
        "eligible_runs": history.eligible_runs,
        "recent_eligible_runs": history.recent_eligible_runs,
        "pattern_matches": [_pattern_match_to_dict(m) for m in history.pattern_matches],
    }


def _error_to_dict(error: ExtractedError) -> dict[str, object]:
    return {
        "error_type": error.error_type,
        "message": error.message,
        "file_location": error.file_location,
        "confidence": error.confidence,
        "raw_lines": error.raw_lines,
        "occurrence_count": error.occurrence_count,
        "step_name": error.step_name,
    }


def _warning_to_dict(warning: ReportWarning) -> dict[str, object]:
    return {"source": warning.source, "message": warning.message}


def _log_coverage_to_dict(coverage: JobLogCoverage) -> dict[str, object]:
    return {
        "total_jobs": coverage.total_jobs,
        "fetched_jobs": coverage.fetched_jobs,
        "failed_job_ids": coverage.failed_job_ids,
    }


def render_json(report: FailureReport) -> str:
    """Render a FailureReport to the machine-readable JSON string consumed by `--json`."""
    # dict keys deliberately mirror dataclass field names so the JSON schema
    # stays coupled to the models rather than drifting into its own vocabulary.
    payload = {
        "run": _run_to_dict(report.run),
        "errors": [_error_to_dict(e) for e in report.errors],
        "commit": _commit_to_dict(report.commit) if report.commit is not None else None,
        "pr": _pr_to_dict(report.pr) if report.pr is not None else None,
        "history": _history_to_dict(report.history) if report.history is not None else None,
        "warnings": [_warning_to_dict(w) for w in report.warnings],
        "log_coverage": (
            _log_coverage_to_dict(report.log_coverage)
            if report.log_coverage is not None
            else None
        ),
    }
    # ensure_ascii=False keeps non-ASCII log content (e.g. Chinese error text)
    # readable instead of escaped; indent=2 for diff-friendly, human-readable output.
    return json.dumps(payload, indent=2, ensure_ascii=False)


def render_patterns_json(report: PatternReport) -> str:
    """Stable JSON for the cache-only repeated-error view."""
    coverage = report.coverage
    payload = {
        "schema_version": "1.0",
        "repo": report.repo,
        "filters": {"workflow": report.workflow, "since": report.since},
        "coverage": {
            "complete_scans": coverage.complete_scans,
            "scan_time_start": coverage.scan_time_start,
            "scan_time_end": coverage.scan_time_end,
            "occurrence_time_start": coverage.occurrence_time_start,
            "occurrence_time_end": coverage.occurrence_time_end,
        },
        "patterns": [
            {
                "fingerprint": pattern.fingerprint,
                "error_type": pattern.error_type,
                "normalized_message": pattern.normalized_message,
                "occurrence_count": pattern.occurrence_count,
                "run_count": pattern.run_count,
                "first_seen": pattern.first_seen,
                "last_seen": pattern.last_seen,
                "latest_run_id": pattern.latest_run_id,
            }
            for pattern in report.patterns
        ],
        "message": report.message,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _compare_error_to_dict(error: CompareError) -> dict[str, object]:
    return {
        "fingerprint": error.fingerprint,
        "error_type": error.error_type,
        "message": error.message,
        "normalized_message": error.normalized_message,
        "file_location": error.file_location,
        "confidence": error.confidence,
        "occurrence_count": error.occurrence_count,
        "step_name": error.step_name,
    }


def render_comparison_json(comparison: RunComparison) -> str:
    """Stable JSON for ``gh compare`` with all three comparison groups."""
    payload = {
        "schema_version": "1.0",
        "run_a": {
            "id": comparison.run_a.id,
            "attempt": comparison.run_a.attempt,
            "workflow_name": comparison.run_a.workflow_name,
            "url": comparison.run_a.url,
        },
        "run_b": {
            "id": comparison.run_b.id,
            "attempt": comparison.run_b.attempt,
            "workflow_name": comparison.run_b.workflow_name,
            "url": comparison.run_b.url,
        },
        "new": [_compare_error_to_dict(error) for error in comparison.new],
        "persisting": [
            {
                "match_type": entry.match_type,
                "similarity": entry.similarity,
                "a": _compare_error_to_dict(entry.a),
                "b": _compare_error_to_dict(entry.b),
            }
            for entry in comparison.persisting
        ],
        "resolved": [_compare_error_to_dict(error) for error in comparison.resolved],
        "warnings": [_warning_to_dict(warning) for warning in comparison.warnings],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def render_offline_json(report: OfflineReport) -> str:
    """Stable offline-only JSON; no GitHub context fields are fabricated."""
    errors = []
    for error in report.errors:
        payload = _error_to_dict(error)
        payload["fingerprint"] = compute_fingerprint(error)
        errors.append(payload)
    result = {
        "mode": report.mode,
        "schema_version": report.schema_version,
        "source": report.source,
        "encoding": report.encoding,
        "language": report.language,
        "error_count": len(errors),
        "errors": errors,
        "message": (
            "" if errors else "No known error patterns matched this log."
        ),
    }
    return json.dumps(result, indent=2, ensure_ascii=False)
