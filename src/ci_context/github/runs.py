"""WorkflowRun data fetching — get run details, list runs, filter by status."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from itertools import islice

import httpx
from github.GithubException import GithubException
from github.WorkflowRun import WorkflowRun as PyGithubWorkflowRun

from ci_context.github.client import GitHubClient
from ci_context.github.exceptions import AttemptNotFoundError, RunNotFoundError
from ci_context.models import WorkflowRunInfo

logger = logging.getLogger(__name__)


def get_run(
    client: GitHubClient,
    owner_repo: str,
    run_id: int,
    *,
    attempt: int | None = None,
) -> WorkflowRunInfo:
    """
    Get a single workflow run details.

    Args:
        client: GitHubClient instance
        owner_repo: Repository in "owner/repo" format
        run_id: Workflow run ID
        attempt: Specific attempt number. When omitted, the latest attempt is
            returned through PyGithub. When provided, the matching GitHub
            attempt endpoint supplies all metadata and 404 becomes
            AttemptNotFoundError instead of falling back to the latest run.

    Returns:
        WorkflowRunInfo dataclass

    Raises:
        RunNotFoundError: If the run id does not exist (GitHub 404).
        AttemptNotFoundError: If the requested attempt does not exist.
    """
    if attempt is not None:
        if attempt < 1:
            raise ValueError("attempt must be at least 1")
        cached = _read_cached_run(run_id, owner_repo, attempt)
        if cached is not None:
            return cached
        run_info = _get_run_attempt(client, owner_repo, run_id, attempt)
        _write_cached_run(run_info, owner_repo, attempt)
        return run_info

    cached = _read_cached_run(run_id, owner_repo, None)
    if cached is not None:
        return cached

    repo = client.get_repo(owner_repo)
    try:
        run = repo.get_workflow_run(run_id)
    except GithubException as e:
        # Only a 404 means the run id is genuinely wrong. Auth failures (401),
        # rate limits (403/429) and the like must surface as themselves — mapping
        # them to RunNotFoundError would have the CLI tell the user "run not
        # found" when the real cause was an expired token or a 30s rate-limit
        # window. GithubException.status is always set (constructor-required),
        # so read it directly rather than getattr-with-default.
        if e.status == 404:
            raise RunNotFoundError(run_id, owner_repo) from e
        raise

    run_info = _to_workflow_run_info(run)
    _write_cached_run(run_info, owner_repo, None)
    return run_info


def _read_cached_run(
    run_id: int, owner_repo: str, attempt: int | None
) -> WorkflowRunInfo | None:
    """Best-effort run-metadata cache read; a cache problem is only a miss."""
    try:
        from ci_context.cache import db as cache_db

        return cache_db.get_run_metadata(run_id, owner_repo, attempt=attempt)
    except Exception as exc:
        logger.warning("Run metadata cache read failed for %s#%d: %s", owner_repo, run_id, exc)
        return None


def _write_cached_run(
    run_info: WorkflowRunInfo, owner_repo: str, attempt: int | None
) -> None:
    """Cache completed runs only so an in-progress snapshot cannot go stale."""
    if run_info.status != "completed":
        return
    try:
        from ci_context.cache import db as cache_db

        cache_db.store_run_metadata(run_info.id, owner_repo, run_info, attempt=attempt)
    except Exception as exc:
        logger.warning(
            "Run metadata cache write failed for %s#%d: %s",
            owner_repo,
            run_info.id,
            exc,
        )


def _get_run_attempt(
    client: GitHubClient,
    owner_repo: str,
    run_id: int,
    attempt: int,
) -> WorkflowRunInfo:
    """Fetch metadata for one specific attempt through the REST API."""
    owner, repo_name = owner_repo.split("/", 1)
    url = f"/repos/{owner}/{repo_name}/actions/runs/{run_id}/attempts/{attempt}"
    try:
        response = client.get(url)
        response.raise_for_status()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            # GitHub returns 404 for both "run missing" and "attempt missing".
            # Probe the run itself so the user gets the right diagnosis.
            try:
                get_run(client, owner_repo, run_id)
            except RunNotFoundError:
                raise
            raise AttemptNotFoundError(run_id, attempt, owner_repo) from e
        raise

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("workflow run attempt response is not a JSON object")
    return _attempt_payload_to_run_info(payload, run_id, attempt)


def _attempt_payload_to_run_info(
    payload: dict[str, object],
    run_id: int,
    attempt: int,
) -> WorkflowRunInfo:
    """Map the JSON of an attempt endpoint to the shared run model."""
    raw_id = payload.get("id")
    raw_attempt = payload.get("run_attempt")
    status = payload.get("status")
    conclusion = payload.get("conclusion")
    name = payload.get("name")
    head_sha = payload.get("head_sha")
    event = payload.get("event")
    url = payload.get("html_url")
    workflow_path = payload.get("path")

    started_at = _parse_iso_datetime(payload.get("run_started_at"))
    updated_at = _parse_iso_datetime(payload.get("updated_at"))
    duration_seconds = (
        (updated_at - started_at).total_seconds()
        if started_at is not None and updated_at is not None
        else None
    )

    return WorkflowRunInfo(
        id=raw_id if isinstance(raw_id, int) else run_id,
        status=status if isinstance(status, str) and status else "unknown",
        conclusion=conclusion if isinstance(conclusion, str) else None,
        workflow_name=name if isinstance(name, str) and name else "Unknown",
        head_sha=head_sha if isinstance(head_sha, str) else "",
        event=event if isinstance(event, str) and event else "unknown",
        created_at=_parse_iso_datetime(payload.get("created_at")) or datetime.now(UTC),
        url=url if isinstance(url, str) else "",
        attempt=raw_attempt if isinstance(raw_attempt, int) else attempt,
        duration_seconds=duration_seconds,
        workflow_path=workflow_path if isinstance(workflow_path, str) else "",
    )


def _parse_iso_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 API timestamp, or return None when absent/invalid."""
    if not isinstance(value, str) or not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def list_workflow_runs(
    client: GitHubClient,
    owner_repo: str,
    workflow_id: int | str | None = None,
    count: int = 30,
    *,
    head_sha: str | None = None,
) -> list[WorkflowRunInfo]:
    """
    Get recent workflow runs.

    Args:
        client: GitHubClient instance
        owner_repo: Repository in "owner/repo" format
        workflow_id: Numeric workflow ID or workflow filename (e.g. "ci.yml");
            GitHub does not accept the workflow display name. None lists runs
            across ALL workflows.
        count: Number of runs to return
        head_sha: Optional commit SHA filter. Used by ``gh pr`` to keep the
            candidate set on the PR's current head only.

    Returns:
        List of WorkflowRunInfo, sorted by created_at descending
    """
    # A negative count would invert islice's slice semantics (all-but-last-N);
    # clamp so callers can never ask for a negative window.
    count = max(count, 0)

    repo = client.get_repo(owner_repo)

    if workflow_id is None:
        # Repo-wide listing: the Repository method enumerates runs across every
        # workflow (no workflow scoping). Callers that want a single workflow's
        # history must pass an explicit workflow_id — _build_history does so
        # to keep history scoped to the same workflow file.
        runs = (
            repo.get_workflow_runs(head_sha=head_sha)
            if head_sha is not None
            else repo.get_workflow_runs()
        )
    elif isinstance(workflow_id, int):
        workflow = repo.get_workflow(workflow_id)
        runs = (
            workflow.get_runs(head_sha=head_sha)
            if head_sha is not None
            else workflow.get_runs()
        )
    else:
        # workflow_id is a filename (GitHub accepts only ID or filename)
        workflow = repo.get_workflow(workflow_id)
        runs = (
            workflow.get_runs(head_sha=head_sha)
            if head_sha is not None
            else workflow.get_runs()
        )

    # islice stops pagination as soon as `count` runs are collected; list(runs)
    # would otherwise materialize every page before slicing.
    run_list = list(islice(runs, count))
    return [_to_workflow_run_info(r) for r in run_list]


def _to_workflow_run_info(run: PyGithubWorkflowRun) -> WorkflowRunInfo:
    """Convert PyGithub WorkflowRun to WorkflowRunInfo dataclass."""
    duration_seconds: float | None = None
    if run.run_started_at and run.updated_at:
        delta = run.updated_at - run.run_started_at
        duration_seconds = delta.total_seconds()

    return WorkflowRunInfo(
        id=run.id,
        status=run.status or "unknown",
        conclusion=run.conclusion,
        workflow_name=run.name or "Unknown",
        head_sha=run.head_sha or "",
        event=run.event or "unknown",
        created_at=run.created_at or datetime.now(),
        url=run.html_url or "",
        attempt=run.run_attempt or 1,
        duration_seconds=duration_seconds,
        workflow_path=run.path if isinstance(run.path, str) else "",
    )
