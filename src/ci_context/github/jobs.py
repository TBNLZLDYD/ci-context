"""Job data fetching and log retrieval — get failed jobs, download job logs."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import httpx
from github.WorkflowJob import WorkflowJob as PyGithubWorkflowJob

from ci_context.github.client import GitHubClient

logger = logging.getLogger(__name__)

# Workflow-run conclusions that represent an actual failure. "startup_failure"
# means the workflow could not start at all (for example invalid YAML).
FAILURE_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}

# Only completed runs with a clear success/failure outcome belong in a failure
# rate denominator. Queued/in-progress, cancelled, skipped, neutral, stale and
# action_required runs are deliberately excluded.
RATE_ELIGIBLE_CONCLUSIONS = FAILURE_CONCLUSIONS | {"success"}

# Consistent truncation marker format: ... (detail) ...
TRUNCATION_MARKER = "... ({detail}) ..."


@dataclass
class StepInfo:
    """Single step summary."""

    name: str
    number: int
    conclusion: str | None


@dataclass
class JobInfo:
    """Lightweight representation of a PyGithub WorkflowJob with step info."""

    id: int
    name: str
    conclusion: str | None
    started_at: datetime | None
    completed_at: datetime | None
    steps: list[StepInfo]


@dataclass(frozen=True)
class LogFetchResult:
    """Text of a job log plus a human-readable reason when the fetch failed."""

    text: str | None
    error: str | None = None


def get_failed_jobs(
    client: GitHubClient,
    owner_repo: str,
    run_id: int,
    attempt: int | None = None,
) -> list[JobInfo]:
    """
    Get all failed jobs for a workflow run.

    When ``attempt`` is given, only the attempt-specific endpoint is used
    (PyGithub only exposes the latest attempt). Its failures propagate so the
    report can never silently show another attempt's jobs.

    Args:
        client: GitHubClient instance
        owner_repo: Repository in "owner/repo" format
        run_id: Workflow run ID
        attempt: Attempt number, or None for the latest attempt

    Returns:
        List of failed JobInfo objects
    """
    if attempt is None:
        return _default_failed_jobs(client, owner_repo, run_id)

    jobs = _fetch_attempt_jobs(client, owner_repo, run_id, attempt)
    # failure, timed_out and startup_failure are the failure conclusions.
    return [job for job in jobs if job.conclusion in FAILURE_CONCLUSIONS]


def _default_failed_jobs(
    client: GitHubClient, owner_repo: str, run_id: int
) -> list[JobInfo]:
    """Fetch failed jobs for the latest attempt via PyGithub (the default path)."""
    repo = client.get_repo(owner_repo)
    run = repo.get_workflow_run(run_id)
    jobs = run.jobs()

    # failure, timed_out and startup_failure are the failure conclusions.
    return [
        _to_job_info(job)
        for job in jobs
        if job.conclusion in FAILURE_CONCLUSIONS
    ]


def _fetch_attempt_jobs(
    client: GitHubClient,
    owner_repo: str,
    run_id: int,
    attempt: int,
) -> list[JobInfo]:
    """Fetch jobs of a specific attempt from the REST attempts endpoint.

    The response shape mirrors the standard jobs endpoint ({"jobs": [...]}).
    Structural surprises (non-object payload, missing "jobs" list) raise so the
    caller falls back to the PyGithub path; the JSON is parsed defensively
    because response.json() is untyped under mypy strict.
    """
    owner, repo_name = owner_repo.split("/", 1)
    url = f"/repos/{owner}/{repo_name}/actions/runs/{run_id}/attempts/{attempt}/jobs"

    # client.get() wraps the raw httpx GET in with_retry so transient 5xx /
    # timeout / connect failures get a single retry instead of failing
    # the whole report on a flaky network.
    jobs: list[JobInfo] = []
    raw_seen = 0
    page = 1
    per_page = 100
    while True:
        separator = "&" if "?" in url else "?"
        response = client.get(f"{url}{separator}per_page={per_page}&page={page}")
        response.raise_for_status()

        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("attempts jobs response is not a JSON object")
        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ValueError("attempts jobs response missing 'jobs' list")
        if not raw_jobs:
            break
        raw_seen += len(raw_jobs)
        jobs.extend(
            _attempt_job_to_info(job)
            for job in raw_jobs
            if isinstance(job, dict)
        )

        total = payload.get("total_count")
        if isinstance(total, int):
            if raw_seen >= total:
                break
        elif len(raw_jobs) < per_page:
            break
        page += 1

    return jobs


def _attempt_job_to_info(payload: dict[str, object]) -> JobInfo:
    """Convert one job object from the attempts endpoint JSON to JobInfo.

    Only "id" is mandatory and must be an int — without it the record is
    untrustworthy, so we raise and let the caller fall back. Everything else is
    best-effort: missing/oddly-typed values become None/"" rather than raising.
    """
    raw_id = payload.get("id")
    if not isinstance(raw_id, int):
        raise ValueError(f"job payload missing integer 'id': {raw_id!r}")

    raw_name = payload.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    raw_conclusion = payload.get("conclusion")
    conclusion = raw_conclusion if isinstance(raw_conclusion, str) else None

    steps: list[StepInfo] = []
    raw_steps = payload.get("steps")
    if isinstance(raw_steps, list):
        for step in raw_steps:
            if isinstance(step, dict):
                parsed = _attempt_step_to_info(step)
                if parsed is not None:
                    steps.append(parsed)

    return JobInfo(
        id=raw_id,
        name=name,
        conclusion=conclusion,
        started_at=_parse_iso_datetime(payload.get("started_at")),
        completed_at=_parse_iso_datetime(payload.get("completed_at")),
        steps=steps,
    )


def _attempt_step_to_info(step: dict[str, object]) -> StepInfo | None:
    """Convert one step object; None when the mandatory "number" is missing."""
    raw_number = step.get("number")
    if not isinstance(raw_number, int):
        return None
    raw_name = step.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    raw_conclusion = step.get("conclusion")
    conclusion = raw_conclusion if isinstance(raw_conclusion, str) else None
    return StepInfo(name=name, number=raw_number, conclusion=conclusion)


def _parse_iso_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp from a JSON value; None when absent/invalid.

    GitHub emits "Z"-suffixed timestamps, but datetime.fromisoformat on Python
    3.11 rejects a trailing "Z" — normalize it to the +00:00 offset first.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def fetch_job_log(client: GitHubClient, owner_repo: str, job_id: int) -> str | None:
    """Download job logs and return only the text (or None on failure)."""
    return fetch_job_log_result(client, owner_repo, job_id).text


def fetch_job_log_result(
    client: GitHubClient, owner_repo: str, job_id: int
) -> LogFetchResult:
    """
    Download job logs via httpx and report why a failure happened.

    The job-level endpoint returns a 302 redirect to plain text (not a zip
    archive). httpx with follow_redirects=True follows this transparently.

    On failure, logs a warning/error and returns ``text=None`` plus a short
    reason. Callers can then surface the gap instead of guessing whether the
    job had no errors.

    Args:
        client: GitHubClient instance
        owner_repo: Repository in "owner/repo" format
        job_id: Job ID

    Returns:
        LogFetchResult with text or an error reason.
    """
    owner, repo_name = owner_repo.split("/", 1)
    url = f"/repos/{owner}/{repo_name}/actions/jobs/{job_id}/logs"

    try:
        # client.get() raises HTTPStatusError once its internal retry
        # is exhausted, which the except blocks below degrade to None.
        response = client.get(url)
        response.raise_for_status()

        raw_log = response.text

        # Empty log: return a marker so callers can surface it
        # rather than silently skipping the job.
        if not raw_log.strip():
            return LogFetchResult("No log output available for this job")

        # Truncate large logs: keep first 1000 + last 1000 lines.
        # Use OR logic — a log that exceeds 10MB OR has >2000 lines needs truncation;
        # AND logic would miss logs with few very long lines.
        lines = raw_log.split("\n")
        if len(raw_log) > 10 * 1024 * 1024 or len(lines) > 2000:
            if len(lines) > 2000:
                skipped = len(lines) - 2000
                raw_log = "\n".join(
                    [
                        *lines[:1000],
                        TRUNCATION_MARKER.format(detail=f"skipped {skipped} lines"),
                        *lines[-1000:],
                    ]
                )
            else:
                # Few lines but huge payload; keep head+tail by character count
                head = raw_log[: 5 * 1024 * 1024]
                tail = raw_log[-5 * 1024 * 1024 :]
                marker = TRUNCATION_MARKER.format(detail="truncated, log > 10 MB")
                raw_log = head + "\n" + marker + "\n" + tail

        return LogFetchResult(raw_log)

    except httpx.HTTPStatusError as e:
        # Distinguish common status codes for better diagnostics
        if e.response.status_code == 404:
            logger.warning("Job %d logs expired or deleted", job_id)
            reason = "logs expired or deleted (HTTP 404)"
        elif e.response.status_code == 401:
            logger.warning("Authentication failed fetching job %d logs", job_id)
            reason = "authentication failed (HTTP 401)"
        elif e.response.status_code == 429:
            logger.warning("Rate limited while fetching job %d logs", job_id)
            reason = "rate limited (HTTP 429)"
        elif e.response.status_code == 403:
            logger.warning("HTTP 403 fetching job %d logs", job_id)
            reason = "permission denied or rate limited (HTTP 403)"
        else:
            logger.warning("HTTP %d fetching job %d logs", e.response.status_code, job_id)
            reason = f"HTTP {e.response.status_code}"
        return LogFetchResult(None, reason)

    except httpx.TimeoutException:
        logger.warning("Timeout fetching job %d logs", job_id)
        return LogFetchResult(None, "request timed out")

    except httpx.RequestError as e:
        # Covers ConnectError, NetworkError, and other transport failures
        logger.warning("Network error fetching job %d logs: %s", job_id, e)
        return LogFetchResult(None, f"network error: {e}")

    except Exception as e:
        # Catch-all for truly unexpected errors (e.g. response.text decoding)
        logger.error("Unexpected error fetching job %d logs: %s", job_id, e)
        return LogFetchResult(None, f"unexpected error: {e}")


def _to_job_info(job: PyGithubWorkflowJob) -> JobInfo:
    """Convert PyGithub WorkflowJob to JobInfo dataclass."""
    steps = [
        StepInfo(
            name=step.name or "",
            number=step.number,
            conclusion=step.conclusion,
        )
        for step in (job.steps or [])
    ]

    return JobInfo(
        id=job.id,
        name=job.name or "",
        conclusion=job.conclusion,
        started_at=job.started_at,
        completed_at=job.completed_at,
        steps=steps,
    )
