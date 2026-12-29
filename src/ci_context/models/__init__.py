"""Pure dataclasses shared across the pipeline.

Run metadata, extracted errors, commit/PR context, and the composite report
live in one module: the classes are small and evolve together, so per-domain
files only added navigation cost.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class WorkflowRunInfo:
    """Structured representation of a GitHub Actions workflow run."""

    id: int
    status: str  # "queued" | "in_progress" | "completed"
    conclusion: str | None  # "success" | "failure" | "cancelled" | None
    workflow_name: str
    head_sha: str
    event: str  # "push" | "pull_request" | ...
    created_at: datetime
    url: str
    attempt: int = 1
    duration_seconds: float | None = None
    workflow_path: str = ""  # e.g. ".github/workflows/ci.yml"


@dataclass
class ExtractedError:
    """
    A single error extracted from CI log text.

    Produced by the error extraction engine (analysis/extractor.py) and consumed
    by the renderers and the fingerprint/matcher modules.
    """

    error_type: str  # "Python Traceback", "npm Error", "Go panic", etc.
    message: str  # Core error message
    file_location: str | None = None  # "src/main.py:42" or None
    confidence: str = "medium"  # "high" | "medium" | "low"
    raw_lines: list[str] = field(default_factory=list)  # Original log lines (up to 5)
    occurrence_count: int = 1  # How many times this error appeared in the run
    step_name: str = ""  # Which step produced this error


@dataclass
class JobLogCoverage:
    """How many failed-job logs were actually available for extraction."""

    total_jobs: int = 0
    fetched_jobs: int = 0
    failed_job_ids: list[int] = field(default_factory=list)


@dataclass
class ReportWarning:
    """A visible note that some context could not be fetched or is incomplete."""

    source: str  # "job_logs" | "commit" | "pr" | "history" | ...
    message: str


@dataclass
class ErrorExtractionResult:
    """Extracted errors plus enough metadata to expose incomplete job logs."""

    errors: list[ExtractedError] = field(default_factory=list)
    coverage: JobLogCoverage = field(default_factory=JobLogCoverage)
    warnings: list[ReportWarning] = field(default_factory=list)


@dataclass
class ChangedFile:
    """A single file changed in a commit."""

    path: str
    additions: int
    deletions: int


@dataclass
class CommitInfo:
    """Structured representation of a git commit relevant to a CI run."""

    sha: str
    message: str
    author: str
    changed_files: list[ChangedFile] = field(default_factory=list)


@dataclass
class ReviewComment:
    """A single PR review comment."""

    author: str
    body: str  # Truncated to 200 chars
    created_at: str


@dataclass
class PRInfo:
    """Structured representation of a pull request that triggered a CI run."""

    number: int
    title: str
    author: str
    status: str  # "open" | "merged" | "closed"
    review_state: str  # "approved" | "changes_requested" | "pending"
    latest_reviews: list[ReviewComment] = field(default_factory=list)
    body_snippet: str = ""  # Truncated to 500 chars


@dataclass
class PatternMatch:
    """A single history pattern match result."""

    fingerprint: str
    match_type: str  # "exact" | "similar" | "new"
    occurrence_count: int
    first_seen: str
    last_seen: str
    related_runs: list[int] = field(default_factory=list)
    commit_pattern_hint: str = ""  # e.g. "All 3 occurrences followed dependency updates"


@dataclass
class HistoryReport:
    """History pattern matching results for a workflow."""

    total_runs_analyzed: int
    failure_rate: str  # "40%"
    recent_failure_rate: str  # "60%"
    trend: str  # "increasing" | "stable" | "decreasing"
    pattern_matches: list[PatternMatch] = field(default_factory=list)
    eligible_runs: int = 0
    recent_eligible_runs: int = 0


@dataclass
class FailureReport:
    """
    The complete failure diagnosis report.

    This is the top-level data structure that all context sources feed into
    and that renderers consume to produce terminal/JSON output.
    """

    run: WorkflowRunInfo
    errors: list[ExtractedError] = field(default_factory=list)
    commit: CommitInfo | None = None
    pr: PRInfo | None = None
    history: HistoryReport | None = None
    warnings: list[ReportWarning] = field(default_factory=list)
    log_coverage: JobLogCoverage | None = None


@dataclass
class PatternAggregate:
    """One recurring fingerprint aggregated from complete cached scans."""

    fingerprint: str
    error_type: str
    normalized_message: str
    occurrence_count: int
    run_count: int
    first_seen: str
    last_seen: str
    latest_run_id: int


@dataclass
class PatternCoverage:
    """What the cache actually contained when a trend report was built."""

    complete_scans: int = 0
    scan_time_start: str | None = None
    scan_time_end: str | None = None
    occurrence_time_start: str | None = None
    occurrence_time_end: str | None = None


@dataclass
class PatternReport:
    """Cache-only repeated-error view for ``gh patterns``."""

    repo: str
    workflow: str | None
    since: str | None
    coverage: PatternCoverage
    patterns: list[PatternAggregate] = field(default_factory=list)
    message: str = ""


@dataclass
class CompareError:
    """One extracted error as shown by a run-to-run comparison."""

    fingerprint: str
    error_type: str
    message: str
    normalized_message: str
    file_location: str | None = None
    confidence: str = "medium"
    occurrence_count: int = 1
    step_name: str = ""


@dataclass
class PersistingError:
    """An error present in both compared runs (exact or similar)."""

    match_type: str  # "exact" | "similar"
    similarity: float
    a: CompareError
    b: CompareError


@dataclass
class ComparedRun:
    """Identity of one side of a comparison."""

    id: int
    attempt: int
    workflow_name: str
    url: str


@dataclass
class RunComparison:
    """New, persisting and resolved errors between two run attempts."""

    run_a: ComparedRun
    run_b: ComparedRun
    new: list[CompareError] = field(default_factory=list)
    persisting: list[PersistingError] = field(default_factory=list)
    resolved: list[CompareError] = field(default_factory=list)
    warnings: list[ReportWarning] = field(default_factory=list)


@dataclass
class OfflineReport:
    """Errors extracted from a local log without any GitHub context."""

    source: str
    encoding: str
    language: str | None
    errors: list[ExtractedError] = field(default_factory=list)
    mode: str = "offline"
    schema_version: str = "1.0"


__all__ = [
    "ChangedFile",
    "CommitInfo",
    "CompareError",
    "ComparedRun",
    "ErrorExtractionResult",
    "ExtractedError",
    "FailureReport",
    "HistoryReport",
    "JobLogCoverage",
    "OfflineReport",
    "PRInfo",
    "PatternAggregate",
    "PatternCoverage",
    "PatternMatch",
    "PatternReport",
    "PersistingError",
    "ReportWarning",
    "ReviewComment",
    "RunComparison",
    "WorkflowRunInfo",
]
