"""Report assembly — turn fetched GitHub data into report building blocks.

Owns the business logic behind ``ci-context gh run``: merging errors across
jobs, scanning historical runs, and reading/writing the fingerprint cache.
Kept out of ``cli/gh.py`` so the command layer stays a thin shell over this
module plus the renderers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import requests
from github.GithubException import GithubException

from ci_context.analysis.extractor import _MAX_ERRORS, extract_errors
from ci_context.analysis.fingerprint import compute_fingerprint, normalize_error_message
from ci_context.analysis.matcher import (
    HistoricalOccurrence,
    build_history_report,
)
from ci_context.analysis.normalizer import normalize_to_text
from ci_context.cache import db as cache_db
from ci_context.github.client import GitHubClient
from ci_context.github.commits import get_commit_context, get_commit_message
from ci_context.github.jobs import (
    FAILURE_CONCLUSIONS,
    RATE_ELIGIBLE_CONCLUSIONS,
    JobInfo,
    fetch_job_log_result,
    get_failed_jobs,
)
from ci_context.github.prs import find_pr_number, get_pr_context
from ci_context.github.runs import list_workflow_runs
from ci_context.models import (
    ErrorExtractionResult,
    ExtractedError,
    FailureReport,
    HistoryReport,
    JobLogCoverage,
    ReportWarning,
    WorkflowRunInfo,
)

logger = logging.getLogger(__name__)

# Confidence ranking for cross-job merge: high > medium > low. Unknown values
# sort last so a future confidence level never silently jumps to the top.
_CONFIDENCE_RANK = {"high": 0, "medium": 1, "low": 2}

# pull_request_target runs are triggered on the target branch but GitHub still
# associates the run id with its PR, so both events are eligible for PR context.
_PR_EVENTS = frozenset({"pull_request", "pull_request_target"})


def assemble_failure_report(
    client: GitHubClient,
    repo_str: str,
    run_info: WorkflowRunInfo,
    *,
    requested_attempt: int | None = None,
    no_pr: bool = False,
    no_history: bool = False,
    max_history: int = 30,
) -> FailureReport:
    """Assemble the complete report for one already-selected run.

    ``requested_attempt`` is kept separate from ``run_info.attempt`` because
    the default (latest) path must keep using PyGithub's latest-attempt jobs,
    while an explicit attempt uses the attempt-specific endpoints. All three
    entry commands (run / last / pr) share this one pipeline.
    """
    report_warnings: list[ReportWarning] = []
    failed_jobs = get_failed_jobs(
        client, repo_str, run_info.id, attempt=requested_attempt
    )
    extraction = extract_errors_from_jobs(client, repo_str, failed_jobs)
    errors = extraction.errors
    report_warnings.extend(extraction.warnings)
    if run_info.conclusion == "startup_failure" and not failed_jobs:
        report_warnings.append(
            ReportWarning(
                source="workflow",
                message=(
                    "The workflow failed to start (startup_failure), so GitHub "
                    "produced no job logs. Check the workflow file and the "
                    "run's startup annotations."
                ),
            )
        )

    commit = get_commit_context(
        client, repo_str, run_info.head_sha, warnings=report_warnings
    )

    pr = None
    if not no_pr and run_info.event in _PR_EVENTS:
        pr_number = find_pr_number(client, repo_str, run_info.id, warnings=report_warnings)
        if pr_number is not None:
            pr = get_pr_context(client, repo_str, pr_number, warnings=report_warnings)

    history = None
    if not no_history:
        history = build_history(
            client,
            repo_str,
            run_info,
            errors,
            max_history,
            warnings=report_warnings,
        )

    return FailureReport(
        run=run_info,
        errors=errors,
        commit=commit,
        pr=pr,
        history=history,
        warnings=report_warnings,
        log_coverage=extraction.coverage,
    )


def iso_utc(dt: datetime) -> str:
    """Serialize a timestamp to a UTC "Z" string regardless of tz flavor.

    Mirrors json_renderer._serialize_created_at so naive ISO strings from
    run.created_at don't leak into outputs that promise a "Z" suffix.
    """
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_errors_from_jobs(
    client: GitHubClient,
    repo_str: str,
    failed_jobs: list[JobInfo],
) -> ErrorExtractionResult:
    """Extract errors from every failed job's log, merging duplicates across jobs.

    A single logical failure often appears in several jobs (e.g. an import error
    in both a lint and a test job). We tag each extracted error with its job's
    name and then merge entries that share (error_type, message) — the merged
    occurrence_count reflects how widely the error spread, which the renderer
    surfaces as repetition. The *first* job to surface an error keeps the
    step_name (the merged entry is never reassigned), so the reported step is
    deterministic regardless of job iteration order.
    """
    merged: dict[tuple[str, str], ExtractedError] = {}
    failed_job_ids: list[int] = []
    messages: list[ReportWarning] = []
    fetched_jobs = 0

    for job in failed_jobs:
        log_result = fetch_job_log_result(client, repo_str, job.id)
        if log_result.text is None:
            # Missing one job's log must not abort the report, but it must be
            # visible: an empty error list is not the same as a clean run.
            failed_job_ids.append(job.id)
            messages.append(
                ReportWarning(
                    source="job_logs",
                    message=(
                        f"Could not read logs for job {job.id} ({job.name}): "
                        f"{log_result.error or 'unknown error'}"
                    ),
                )
            )
            continue
        fetched_jobs += 1
        normalized = normalize_to_text(log_result.text)
        for error in extract_errors(normalized):
            error.step_name = job.name
            key = (error.error_type, error.message)
            if key in merged:
                merged[key].occurrence_count += error.occurrence_count
            else:
                merged[key] = error

    # extract_errors caps at _MAX_ERRORS *per job*, so merging across jobs can
    # exceed the shared report cap (10, confidence-sorted).
    # Sort by confidence rank (high first) then re-apply the shared cap.
    results = list(merged.values())
    results.sort(key=lambda e: _CONFIDENCE_RANK.get(e.confidence, 99))
    return ErrorExtractionResult(
        errors=results[:_MAX_ERRORS],
        coverage=JobLogCoverage(
            total_jobs=len(failed_jobs),
            fetched_jobs=fetched_jobs,
            failed_job_ids=failed_job_ids,
        ),
        warnings=messages,
    )


def _workflow_file_from_path(path: str) -> str | None:
    """Return the listing endpoint's filename form from a run's workflow path."""
    normalized = path.replace("\\", "/").strip()
    if not normalized:
        return None
    name = normalized.rsplit("/", 1)[-1].strip()
    return name or None


def build_history(
    client: GitHubClient,
    repo_str: str,
    run_info: WorkflowRunInfo,
    errors: list[ExtractedError],
    max_history: int,
    *,
    warnings: list[ReportWarning] | None = None,
) -> HistoryReport | None:
    """Match the current errors against past runs of the same workflow.

    History is strictly best-effort: any unexpected failure inside this helper
    logs a warning and returns None so a history hiccup never crashes the
    report that the user actually asked for.
    """
    notices = warnings if warnings is not None else []
    try:
        # Use the workflow path already stored on the run.  Never fall back to
        # a repo-wide history: comparing against other workflows would make
        # the rates and fingerprints silently wrong.
        workflow_file = _workflow_file_from_path(run_info.workflow_path)
        if workflow_file is None:
            logger.warning(
                "Could not determine workflow for run %d; history analysis skipped",
                run_info.id,
            )
            notices.append(
                ReportWarning(
                    source="history",
                    message=(
                        "History analysis skipped: could not determine this run's workflow."
                    ),
                )
            )
            return None

        runs = list_workflow_runs(
            client,
            repo_str,
            workflow_id=workflow_file,
            count=max_history,
        )
        # Exclude the current run so its own errors aren't counted as history.
        historical = [r for r in runs if r.id != run_info.id]
        total = len(historical)
        eligible = [
            r for r in historical if r.conclusion in RATE_ELIGIBLE_CONCLUSIONS
        ]
        failed = [r for r in eligible if r.conclusion in FAILURE_CONCLUSIONS]
        failed_runs = len(failed)

        # Recent window = first min(10, total) runs; runs are created_at desc,
        # so the first entries are the most recent.
        recent = historical[:10]
        recent_eligible = [
            r for r in recent if r.conclusion in RATE_ELIGIBLE_CONCLUSIONS
        ]
        recent_failed = sum(
            1 for r in recent_eligible if r.conclusion in FAILURE_CONCLUSIONS
        )

        # The per-run fingerprint scan is the expensive part (one commit message
        # + every failed job's log per failed run). match_errors() returns []
        # for an empty input anyway, so skip the scan entirely when there is
        # nothing to match — the rates/trend below still come for free.
        fps: dict[str, list[HistoricalOccurrence]] = {}
        if errors:
            # Cache hits come from fresh, complete scan records.  Occurrence
            # rows alone are not enough: a failed run with zero extracted
            # errors has no occurrence rows, while a partial scan must never
            # be treated as finished.  A cache read failure must NOT abort
            # history — fall through to the all-API path and treat every run
            # as a cache miss.
            cached: dict[str, list[HistoricalOccurrence]] = {}
            cached_keys: set[tuple[int, int]] = set()
            # Index cached occurrences by (run id, attempt) so a cache hit
            # below is O(occurrences of that run) instead of re-walking every
            # cached fingerprint for each failed run.
            cached_by_run: dict[tuple[int, int], list[tuple[str, HistoricalOccurrence]]] = {}
            try:
                cached_keys = cache_db.get_complete_scan_keys(repo=repo_str)
                cached = cache_db.get_fingerprint_occurrences(repo=repo_str)
                for fp, occs in cached.items():
                    for occ in occs:
                        key = (occ.run_id, occ.attempt)
                        cached_by_run.setdefault(key, []).append((fp, occ))
            except Exception as cache_exc:
                cached_keys = set()
                cached_by_run = {}
                logger.warning("Cache read failed in history scan: %s", cache_exc)
                notices.append(
                    ReportWarning(
                        source="history",
                        message=(
                            f"History cache read failed; scanned from the API instead: "
                            f"{cache_exc}"
                        ),
                    )
                )

            for run in failed:
                cache_key = (run.id, run.attempt)
                if cache_key in cached_keys:
                    # Cache hit: rebuild the per-fingerprint occurrence
                    # list from cached data instead of re-fetching the
                    # job logs.  All cached fingerprints for this run are
                    # added — the matcher only consults ones matching the
                    # current errors, so extra entries are harmless.
                    for fp, occ in cached_by_run.get(cache_key, []):
                        fps.setdefault(fp, []).append(occ)
                    continue

                # Cache miss: full extraction.  Per-run commit message is
                # fetched once and shared by all of that run's error
                # occurrences — one request per failed run, not per error.
                try:
                    run_fp_to_error, _failed_job_ids, commit_message = _scan_run_and_cache(
                        client, repo_str, run, workflow_file or "", notices
                    )
                    run_timestamp = iso_utc(run.created_at)
                    for fp, error in run_fp_to_error.items():
                        occ = HistoricalOccurrence(
                            run_id=run.id,
                            timestamp=run_timestamp,
                            commit_message=commit_message,
                            error_type=error.error_type,
                            normalized_message=normalize_error_message(error),
                            attempt=run.attempt,
                        )
                        fps.setdefault(fp, []).append(occ)
                except (GithubException, httpx.HTTPStatusError) as api_exc:
                    # Rate-limit/auth (403/429) are *stateful*: once one run
                    # trips the limit, every later run in the window will too, so
                    # abort history now rather than log an identical warning per
                    # run and stall through each one.
                    status = getattr(api_exc, "status", None)
                    if status is None and isinstance(api_exc, httpx.HTTPStatusError):
                        status = api_exc.response.status_code
                    if status in (403, 429):
                        raise
                    # Other API failures degrade just this run so history keeps
                    # scanning; a single bad run must not wipe the whole window.
                    logger.warning(
                        "History scan failed for run %d in %s: %s",
                        run.id,
                        repo_str,
                        api_exc,
                    )
                    notices.append(
                        ReportWarning(
                            source="history",
                            message=f"History scan failed for run {run.id}: {api_exc}",
                        )
                    )
                    continue
                except (httpx.TransportError, requests.exceptions.RequestException) as net_exc:
                    # Transient network failure on one historical run — degrade
                    # this run and keep scanning. Log fetches already return a
                    # reason; this mainly covers the get_commit_message /
                    # get_failed_jobs paths. PyGithub's requests session raises
                    # its own transport errors (rather than wrapping them in
                    # GithubException), hence both types.
                    logger.warning(
                        "History scan failed for run %d in %s: %s",
                        run.id,
                        repo_str,
                        net_exc,
                    )
                    notices.append(
                        ReportWarning(
                            source="history",
                            message=f"History scan failed for run {run.id}: {net_exc}",
                        )
                    )
                    continue

        # matcher reads occs[0]/occs[-1] as first/last seen, so each list must
        # be ordered oldest-first even though we scanned runs newest-first.
        for occs in fps.values():
            occs.sort(key=lambda o: o.timestamp)

        return build_history_report(
            errors,
            fps,
            total_runs=total,
            failed_runs=failed_runs,
            recent_total_runs=len(recent_eligible),
            recent_failed_runs=recent_failed,
            eligible_runs=len(eligible),
            recent_eligible_runs=len(recent_eligible),
        )
    except Exception as e:
        # History is auxiliary context — never let it take down the report.
        logger.warning("History analysis failed for run %d: %s", run_info.id, e)
        notices.append(
            ReportWarning(
                source="history",
                message=f"History analysis failed: {e}",
            )
        )
        return None


def _scan_run_and_cache(
    client: GitHubClient,
    repo_str: str,
    run: WorkflowRunInfo,
    workflow_file: str,
    notices: list[ReportWarning],
) -> tuple[dict[str, ExtractedError], list[int], str]:
    """Scan one failed run and persist its complete/partial result."""
    commit_message = get_commit_message(
        client, repo_str, run.head_sha, warnings=notices
    )
    # Collect fingerprints per run first: the same error in two jobs of one
    # run must count as ONE occurrence, otherwise occurrence_count inflates
    # and related_runs duplicates run ids.
    run_fp_to_error: dict[str, ExtractedError] = {}
    failed_job_ids: list[int] = []
    log_failure_reasons: list[str] = []
    for job in get_failed_jobs(client, repo_str, run.id):
        log_result = fetch_job_log_result(client, repo_str, job.id)
        if log_result.text is None:
            failed_job_ids.append(job.id)
            log_failure_reasons.append(log_result.error or "unknown error")
            continue
        for error in extract_errors(normalize_to_text(log_result.text)):
            run_fp_to_error[compute_fingerprint(error)] = error
    if failed_job_ids:
        notices.append(
            ReportWarning(
                source="history",
                message=(
                    f"History run {run.id}: {len(failed_job_ids)} job "
                    f"log(s) could not be read; this run was not cached "
                    f"and will be retried ({log_failure_reasons[0]})."
                ),
            )
        )
    run_timestamp = iso_utc(run.created_at)
    try:
        cache_db.store_fingerprints(
            run.id,
            repo_str,
            commit_message,
            run_timestamp,
            {
                fp: (error.error_type, normalize_error_message(error))
                for fp, error in run_fp_to_error.items()
            },
            attempt=run.attempt,
            workflow_file=workflow_file,
            complete=not failed_job_ids,
            failed_job_ids=tuple(failed_job_ids),
        )
    except Exception as store_exc:
        logger.warning("Cache write failed for run %d: %s", run.id, store_exc)
        notices.append(
            ReportWarning(
                source="history",
                message=f"History cache write failed for run {run.id}: {store_exc}",
            )
        )
    return run_fp_to_error, failed_job_ids, commit_message


def scan_recent_failed_runs(
    client: GitHubClient,
    repo_str: str,
    limit: int,
    *,
    workflow_file: str | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[ReportWarning]:
    """Actively scan up to ``limit`` recent failed runs into the cache.

    ``limit`` is a ceiling: if the bounded recent-run window yields fewer
    failures, only those are scanned. Fresh complete scan rows are reused;
    partial scans stay excluded from aggregation and are retried next time.
    Per-run failures become warnings so one bad run never discards the scans
    that already succeeded.
    """
    if limit < 1:
        raise ValueError("scan limit must be at least 1")
    notices: list[ReportWarning] = []
    runs = list_workflow_runs(
        client,
        repo_str,
        workflow_id=workflow_file,
        count=max(limit * 5, 30),
    )
    failed = [r for r in runs if r.conclusion in FAILURE_CONCLUSIONS][:limit]
    if not failed:
        workflow_note = f" (workflow {workflow_file})" if workflow_file else ""
        notices.append(
            ReportWarning(
                source="scan",
                message=(
                    f"No failed runs found in the recent window for {repo_str}"
                    f"{workflow_note}."
                ),
            )
        )
        return notices

    cached_keys: set[tuple[int, int]] = set()
    try:
        cached_keys = cache_db.get_complete_scan_keys(repo=repo_str)
    except Exception as cache_exc:
        logger.warning("Cache read failed before active scan: %s", cache_exc)
        notices.append(
            ReportWarning(
                source="scan",
                message=f"Cache read failed; scans will be fetched from the API: {cache_exc}",
            )
        )

    for index, run in enumerate(failed, start=1):
        if (run.id, run.attempt) in cached_keys:
            if progress is not None:
                progress(f"[{index}/{len(failed)}] Run {run.id} attempt {run.attempt}: cached")
            continue
        if progress is not None:
            progress(f"[{index}/{len(failed)}] Scanning run {run.id} attempt {run.attempt}...")
        run_workflow = workflow_file or (_workflow_file_from_path(run.workflow_path) or "")
        try:
            _errors, failed_job_ids, _commit = _scan_run_and_cache(
                client, repo_str, run, run_workflow, notices
            )
        except (GithubException, httpx.HTTPStatusError) as api_exc:
            status = getattr(api_exc, "status", None)
            if status is None and isinstance(api_exc, httpx.HTTPStatusError):
                status = api_exc.response.status_code
            notices.append(
                ReportWarning(
                    source="scan",
                    message=f"Scan failed for run {run.id}: {api_exc}",
                )
            )
            if status in (403, 429):
                notices.append(
                    ReportWarning(
                        source="scan",
                        message=(
                            "Stopped active scanning after a rate-limit/permission "
                            "response; already scanned runs remain cached."
                        ),
                    )
                )
                break
            continue
        except (httpx.TransportError, requests.exceptions.RequestException) as net_exc:
            notices.append(
                ReportWarning(
                    source="scan",
                    message=f"Scan failed for run {run.id}: {net_exc}",
                )
            )
            continue
        if progress is not None:
            state = "scanned (partial; will retry)" if failed_job_ids else "scanned"
            progress(f"[{index}/{len(failed)}] Run {run.id}: {state}")
    return notices


def cache_extraction_result(
    client: GitHubClient,
    repo_str: str,
    run_info: WorkflowRunInfo,
    extraction: ErrorExtractionResult,
    *,
    warnings: list[ReportWarning] | None = None,
) -> None:
    """Persist an already-extracted run result for later cache-only views.

    Used by ``gh compare``, which fetches errors directly for both attempts.
    Partial job-log coverage is stored as ``partial`` and therefore cannot
    become a cache hit or enter ``gh patterns`` aggregation.
    """
    notices = warnings if warnings is not None else []
    workflow_file = _workflow_file_from_path(run_info.workflow_path) or ""
    complete = (
        not extraction.coverage.failed_job_ids
        and extraction.coverage.fetched_jobs == extraction.coverage.total_jobs
    )
    try:
        commit_message = get_commit_message(
            client, repo_str, run_info.head_sha, warnings=notices
        )
        cache_db.store_fingerprints(
            run_info.id,
            repo_str,
            commit_message,
            iso_utc(run_info.created_at),
            {
                compute_fingerprint(error): (
                    error.error_type,
                    normalize_error_message(error),
                )
                for error in extraction.errors
            },
            attempt=run_info.attempt,
            workflow_file=workflow_file,
            complete=complete,
            failed_job_ids=tuple(extraction.coverage.failed_job_ids),
        )
    except Exception as exc:
        logger.warning("Could not cache comparison scan for run %d: %s", run_info.id, exc)
        notices.append(
            ReportWarning(
                source="cache",
                message=f"Could not cache comparison scan for run {run_info.id}: {exc}",
            )
        )
