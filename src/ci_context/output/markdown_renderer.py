"""Markdown report renderer — shareable plain-text output with no ANSI."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import urlparse

from ci_context.models import ExtractedError, FailureReport

# Raw logs can carry more than SGR colors (erase-line, hyperlink OSC, ...).
# Strip every escape form so terminal control sequences never reach Markdown.
_ANSI_RE = re.compile(
    r"""
    \x1b\][^\x07\x1b]*(?:\x07|\x1b\\)   # OSC ... BEL/ST
    | \x1b\[[0-?]*[ -/]*[@-~]            # CSI ...
    | \x1b[@-Z\\-_]                      # other two-byte escapes
    """,
    re.VERBOSE,
)


def _clean(text: object) -> str:
    return _ANSI_RE.sub("", str(text))


def _owner_repo(url: str) -> str:
    # Clean before parsing: an ANSI-wrapped URL would otherwise be split at the
    # escape's "[" and yield a garbage owner/repo in Quick Actions.
    segments = urlparse(_clean(url)).path.strip("/").split("/")
    if len(segments) >= 2:
        return f"{segments[0]}/{segments[1]}"
    return ""


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "N/A"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _timestamp(dt: datetime) -> str:
    # FailureReport timestamps are naive UTC or aware; normalize aware values
    # so Markdown never relabels a non-UTC instant as local time.
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _error_lines(heading: list[str], error: ExtractedError, limit: int) -> None:
    heading.append(f"### {_clean(error.error_type)}")
    heading.append("")
    heading.append(f"- Confidence: **{_clean(error.confidence)}**")
    heading.append(f"- Message: {_clean(error.message)}")
    if error.file_location:
        heading.append(f"- File: `{_clean(error.file_location)}`")
    if error.step_name:
        heading.append(f"- Step: {_clean(error.step_name)}")
    heading.append(f"- Occurrence: {error.occurrence_count}")
    if limit > 0 and error.raw_lines:
        heading.append("")
        heading.append("```text")
        for raw in error.raw_lines[:limit]:
            heading.append(_clean(raw))
        heading.append("```")
    heading.append("")


def render_markdown(report: FailureReport, *, error_lines: int = 5) -> str:
    """Render every section and warning of a FailureReport as Markdown."""
    lines: list[str] = ["# CI Failure Report", ""]
    run = report.run
    lines.extend(
        [
            "## Run Overview",
            "",
            f"- Run: **#{run.id}**",
            f"- Workflow: {_clean(run.workflow_name)}",
            f"- Conclusion: {_clean(run.conclusion or 'unknown')}",
            f"- Attempt: {run.attempt}",
            f"- Triggered by: {_clean(run.event)}",
            f"- Head SHA: `{_clean(run.head_sha)}`",
            f"- Created: {_timestamp(run.created_at)}",
            f"- Duration: {_duration(run.duration_seconds)}",
            f"- URL: {_clean(run.url)}",
            "",
        ]
    )

    coverage = report.log_coverage
    coverage_gap = coverage is not None and coverage.fetched_jobs < coverage.total_jobs
    if report.warnings or coverage_gap:
        lines.extend(["## Data Gaps & Warnings", ""])
        if coverage_gap and coverage is not None:
            missing = ", ".join(str(job_id) for job_id in coverage.failed_job_ids)
            lines.append(
                f"- Job logs: {coverage.fetched_jobs} of {coverage.total_jobs} read; "
                f"missing job ids: {missing or 'unknown'}"
            )
        for warning in report.warnings:
            lines.append(f"- **[{_clean(warning.source)}]** {_clean(warning.message)}")
        lines.append("")

    lines.extend([f"## Extracted Errors ({len(report.errors)} found)", ""])
    if not report.errors:
        lines.extend(["_No errors extracted._", ""])
    for error in report.errors:
        _error_lines(lines, error, max(0, error_lines))

    lines.extend(["## Commit Context", ""])
    if report.commit is None:
        lines.extend(["_No commit context available._", ""])
    else:
        commit = report.commit
        subject = commit.message.splitlines()[0] if commit.message else ""
        lines.append(f"- SHA: `{_clean(commit.sha)}`")
        lines.append(f"- Message: {_clean(subject)}")
        lines.append(f"- Author: {_clean(commit.author)}")
        for changed in commit.changed_files:
            lines.append(
                f"- `{_clean(changed.path)}` (+{changed.additions} / -{changed.deletions})"
            )
        lines.append("")

    lines.extend(["## PR Context", ""])
    if report.pr is None:
        lines.extend(["_No PR context available._", ""])
    else:
        pr = report.pr
        lines.append(f"- PR: **#{pr.number}** — {_clean(pr.title)}")
        lines.append(f"- Author: {_clean(pr.author)}")
        lines.append(f"- Status: {_clean(pr.status)}")
        lines.append(f"- Review state: {_clean(pr.review_state)}")
        if pr.body_snippet:
            lines.append(f"- Body: {_clean(pr.body_snippet)}")
        for review in pr.latest_reviews:
            lines.append(f"- Review by {_clean(review.author)}: {_clean(review.body)}")
        lines.append("")

    lines.extend(["## History Pattern", ""])
    history = report.history
    if history is None:
        lines.extend(["_History analysis skipped._", ""])
    else:
        lines.append(f"- Runs analyzed: {history.total_runs_analyzed}")
        for match in history.pattern_matches:
            lines.append(
                f"- **[{_clean(match.match_type)}]** `{_clean(match.fingerprint)}` — "
                f"occurred {match.occurrence_count} times"
            )
            lines.append(
                f"  - First: {_clean(match.first_seen)} · Last: {_clean(match.last_seen)}"
            )
            if match.commit_pattern_hint:
                lines.append(f"  - {_clean(match.commit_pattern_hint)}")
        lines.append(
            f"- Failure rate: {_clean(history.failure_rate)} overall · "
            f"{_clean(history.recent_failure_rate)} recent · trend: {_clean(history.trend)}"
        )
        if history.eligible_runs:
            lines.append(
                f"- Rates based on {history.eligible_runs} completed run(s); "
                f"{history.recent_eligible_runs} in the recent window."
            )
        lines.append("")

    repo = _owner_repo(run.url) or "<owner/repo>"
    attempt = f" --attempt {run.attempt}" if run.attempt else ""
    lines.extend(["## Quick Actions", "", "```bash"])
    lines.append(f"gh run view {run.id} --repo {repo}{attempt} --log")
    lines.append(f"gh run rerun {run.id} --repo {repo} --failed")
    if report.commit is not None:
        lines.append(f"gh browse {_clean(report.commit.sha)[:7]} --repo {repo}")
    if report.pr is not None:
        lines.append(f"gh pr view {report.pr.number} --repo {repo}")
    lines.extend(["```", ""])
    return "\n".join(lines)
