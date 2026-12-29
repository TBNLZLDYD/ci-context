"""`ci-context gh` sub-command group — GitHub Actions commands."""

from __future__ import annotations

import io
import json
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from ci_context.analysis.comparison import build_run_comparison
from ci_context.analysis.extractor import _MAX_RAW_LINES
from ci_context.analysis.matcher import compute_trend
from ci_context.analysis.patterns import apply_user_patterns
from ci_context.cache.db import aggregate_patterns, parse_since_days
from ci_context.cli.repo_utils import resolve_repo
from ci_context.config import load_config
from ci_context.github.auth import resolve_token
from ci_context.github.client import GitHubClient
from ci_context.github.exceptions import (
    AttemptNotFoundError,
    AuthError,
    PRNotFoundError,
    RateLimitError,
    RunNotFoundError,
)
from ci_context.github.jobs import (
    FAILURE_CONCLUSIONS,
    RATE_ELIGIBLE_CONCLUSIONS,
    get_failed_jobs,
)
from ci_context.github.prs import find_pr_number, get_pr_head_sha, upsert_pr_comment
from ci_context.github.runs import get_run, list_workflow_runs
from ci_context.models import FailureReport, ReportWarning, WorkflowRunInfo
from ci_context.output.insight_renderer import render_comparison, render_patterns
from ci_context.output.json_renderer import (
    render_comparison_json,
    render_json,
    render_patterns_json,
)
from ci_context.output.markdown_renderer import render_markdown
from ci_context.output.rich_renderer import render_report
from ci_context.report_builder import (
    assemble_failure_report,
    cache_extraction_result,
    extract_errors_from_jobs,
    scan_recent_failed_runs,
)
from ci_context.report_builder import iso_utc as _iso_utc
from ci_context.selection import select_latest_failed_run

gh_app = typer.Typer(
    name="gh",
    help="GitHub Actions commands.",
    no_args_is_help=True,
)

# All status/progress/error messages go to stderr so stdout carries nothing but
# the renderer output — that keeps `ci-context gh run ... | jq .` piping clean.
console = Console(stderr=True)

_MAX_RUN_LOOKBACK = 100
_MAX_SCAN_RUNS = 100


def _validate_output_flags(json_output: bool, markdown_output: bool) -> None:
    if json_output and markdown_output:
        console.print(Text("Error: --markdown and --json cannot be used together.", style="red"))
        raise typer.Exit(2)


def _resolve_token_or_exit(token: str | None) -> str:
    try:
        return resolve_token(token)
    except AuthError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc


def _resolve_repo_or_exit(repo: str | None) -> str:
    try:
        return resolve_repo(repo)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc


def _resolve_auth_and_repo(token: str | None, repo: str | None) -> tuple[str, str]:
    resolved_token = _resolve_token_or_exit(token)
    console.print("[dim]Authenticated as ci-context user[/dim]")
    return resolved_token, _resolve_repo_or_exit(repo)


def _check_rate_limit(client: GitHubClient) -> None:
    try:
        client.check_rate_limit(min_remaining=10)
    except RateLimitError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc


def _apply_config_patterns() -> None:
    config = load_config()
    apply_user_patterns(config.patterns)
    for warning in config.warnings:
        console.print(Text(f"Warning [config]: {warning}", style="yellow"))


def _print_report_warnings(report: FailureReport) -> None:
    for warning in report.warnings:
        console.print(Text(f"Warning [{warning.source}]: {warning.message}", style="yellow"))


def _emit_report(
    report: FailureReport,
    *,
    json_output: bool,
    markdown_output: bool,
    no_color: bool,
    error_lines: int,
) -> None:
    if json_output:
        typer.echo(render_json(report))
    elif markdown_output:
        typer.echo(render_markdown(report, error_lines=error_lines))
    else:
        typer.echo(render_report(report, no_color=no_color, error_lines=error_lines))


def _publish_comment(client: GitHubClient, repo_str: str, report: FailureReport) -> None:
    pr_number = report.pr.number if report.pr is not None else None
    if pr_number is None:
        pr_number = find_pr_number(
            client, repo_str, report.run.id, warnings=report.warnings
        )
    if pr_number is None:
        report.warnings.append(
            ReportWarning(
                source="comment",
                message=(
                    f"No pull request is associated with run {report.run.id}; "
                    "skipped --comment."
                ),
            )
        )
        return
    action = upsert_pr_comment(
        client,
        repo_str,
        pr_number,
        report.run.id,
        render_markdown(report),
        warnings=report.warnings,
    )
    if action is not None:
        console.print(Text(f"PR comment {action} on PR #{pr_number}.", style="dim"))


def _emit_no_failed_run(json_output: bool, message: str) -> NoReturn:
    console.print(Text(message, style="yellow"))
    if json_output:
        typer.echo(
            json.dumps(
                {"status": "no_failed_run", "message": message},
                indent=2,
                ensure_ascii=False,
            )
        )
    raise typer.Exit(0)


def _warn_about_candidates(selected: WorkflowRunInfo, candidates: list[WorkflowRunInfo]) -> None:
    console.print(
        Text(
            f"Multiple failed runs found; analyzing the latest run {selected.id} "
            f"({selected.workflow_name}).",
            style="yellow",
        )
    )
    for run in candidates:
        console.print(
            Text(
                f"  Other candidate: run {run.id} — {run.workflow_name} — {run.url}",
                style="yellow",
            )
        )


@gh_app.command("run")
def run_command(
    ctx: typer.Context,
    run_id: int = typer.Argument(..., help="GitHub Actions run ID."),
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    attempt: int | None = typer.Option(None, "--attempt", help="Attempt number (default: latest)."),
    force: bool = typer.Option(False, "--force", help="Analyze non-failure runs."),
    no_history: bool = typer.Option(False, "--no-history", help="Skip history pattern matching."),
    no_pr: bool = typer.Option(False, "--no-pr", help="Skip PR context fetching."),
    max_history: int = typer.Option(30, "--max-history", help="Number of historical runs."),
    error_lines: int = typer.Option(
        5,
        "--error-lines",
        help=f"Raw log lines per error (max {_MAX_RAW_LINES}).",
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    markdown_output: Annotated[
        bool, typer.Option("--markdown", help="Output as Markdown.")
    ] = False,
    comment: Annotated[
        bool,
        typer.Option("--comment", help="Create or update the report comment on the run's PR."),
    ] = False,
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Analyze a single GitHub Actions run and generate a failure report."""
    verbose = ctx.obj.get("verbose", False)
    _validate_output_flags(json_output, markdown_output)

    if attempt is not None and attempt < 1:
        console.print("[red]Error:[/red] --attempt must be at least 1.")
        raise typer.Exit(1)

    resolved_token, repo_str = _resolve_auth_and_repo(token, repo)
    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _check_rate_limit(client)
            run_info = get_run(client, repo_str, run_id, attempt=attempt)

            if not force:
                if run_info.conclusion is None:
                    console.print(
                        f"[yellow]Run {run_id} is still in progress.[/yellow] "
                        "Wait for it to finish or use --force to analyze anyway."
                    )
                    raise typer.Exit(0)
                if run_info.conclusion not in FAILURE_CONCLUSIONS:
                    conclusion_display = run_info.conclusion or "unknown"
                    console.print(
                        f"[green]Run {run_id} concluded with "
                        f"'{conclusion_display}'.[/green] "
                        "Use --force to analyze anyway."
                    )
                    raise typer.Exit(0)

            _apply_config_patterns()
            report = assemble_failure_report(
                client,
                repo_str,
                run_info,
                requested_attempt=attempt,
                no_pr=no_pr,
                no_history=no_history,
                max_history=max_history,
            )
            if comment:
                _publish_comment(client, repo_str, report)
            _print_report_warnings(report)
            _emit_report(
                report,
                json_output=json_output,
                markdown_output=markdown_output,
                no_color=no_color,
                error_lines=error_lines,
            )
    except typer.Exit:
        raise
    except (RunNotFoundError, AttemptNotFoundError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


@gh_app.command("last")
def last_command(
    ctx: typer.Context,
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    workflow: str | None = typer.Option(
        None, "--workflow", help="Only consider runs of this workflow file (e.g. ci.yml)."
    ),
    force: bool = typer.Option(
        False, "--force", help="Accepted for parity with gh run; last always selects failures."
    ),
    no_history: bool = typer.Option(False, "--no-history", help="Skip history pattern matching."),
    no_pr: bool = typer.Option(False, "--no-pr", help="Skip PR context fetching."),
    max_history: int = typer.Option(30, "--max-history", help="Number of historical runs."),
    error_lines: int = typer.Option(
        5, "--error-lines", help=f"Raw log lines per error (max {_MAX_RAW_LINES})."
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    markdown_output: Annotated[
        bool, typer.Option("--markdown", help="Output as Markdown.")
    ] = False,
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Analyze the most recent failed run in the repository."""
    verbose = ctx.obj.get("verbose", False)
    _validate_output_flags(json_output, markdown_output)
    resolved_token, repo_str = _resolve_auth_and_repo(token, repo)
    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _check_rate_limit(client)
            _apply_config_patterns()
            runs = list_workflow_runs(
                client,
                repo_str,
                workflow_id=workflow,
                count=_MAX_RUN_LOOKBACK,
            )
            selection = select_latest_failed_run(runs)
            if selection.selected is None:
                scope = f" for workflow {workflow}" if workflow else ""
                _emit_no_failed_run(
                    json_output,
                    f"No failed workflow runs found in the last {len(runs)} run(s) "
                    f"for {repo_str}{scope}.",
                )
            assert selection.selected is not None
            if selection.candidates:
                _warn_about_candidates(selection.selected, selection.candidates)
            report = assemble_failure_report(
                client,
                repo_str,
                selection.selected,
                no_pr=no_pr,
                no_history=no_history,
                max_history=max_history,
            )
            _print_report_warnings(report)
            _emit_report(
                report,
                json_output=json_output,
                markdown_output=markdown_output,
                no_color=no_color,
                error_lines=error_lines,
            )
            _ = force
    except typer.Exit:
        raise
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


@gh_app.command("pr")
def pr_command(
    ctx: typer.Context,
    pr_number: int = typer.Argument(..., help="Pull request number."),
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    workflow: str | None = typer.Option(
        None, "--workflow", help="Only consider runs of this workflow file (e.g. ci.yml)."
    ),
    force: bool = typer.Option(
        False, "--force", help="Accepted for parity with gh run; pr always selects failures."
    ),
    no_history: bool = typer.Option(False, "--no-history", help="Skip history pattern matching."),
    no_pr: bool = typer.Option(False, "--no-pr", help="Skip PR context fetching."),
    max_history: int = typer.Option(30, "--max-history", help="Number of historical runs."),
    error_lines: int = typer.Option(
        5, "--error-lines", help=f"Raw log lines per error (max {_MAX_RAW_LINES})."
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    markdown_output: Annotated[
        bool, typer.Option("--markdown", help="Output as Markdown.")
    ] = False,
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Analyze the newest failed run on the current head of a pull request."""
    verbose = ctx.obj.get("verbose", False)
    _validate_output_flags(json_output, markdown_output)
    if pr_number < 1:
        console.print("[red]Error:[/red] PR number must be at least 1.")
        raise typer.Exit(1)
    resolved_token, repo_str = _resolve_auth_and_repo(token, repo)
    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _check_rate_limit(client)
            _apply_config_patterns()
            head_sha = get_pr_head_sha(client, repo_str, pr_number)
            runs = list_workflow_runs(
                client,
                repo_str,
                workflow_id=workflow,
                count=_MAX_RUN_LOOKBACK,
                head_sha=head_sha,
            )
            selection = select_latest_failed_run(runs)
            if selection.selected is None:
                _emit_no_failed_run(
                    json_output,
                    f"No failed workflow runs for PR #{pr_number} on its current head "
                    f"{head_sha[:12]}; not falling back to older commits.",
                )
            assert selection.selected is not None
            if selection.candidates:
                _warn_about_candidates(selection.selected, selection.candidates)
            report = assemble_failure_report(
                client,
                repo_str,
                selection.selected,
                no_pr=no_pr,
                no_history=no_history,
                max_history=max_history,
            )
            _print_report_warnings(report)
            _emit_report(
                report,
                json_output=json_output,
                markdown_output=markdown_output,
                no_color=no_color,
                error_lines=error_lines,
            )
            _ = force
    except typer.Exit:
        raise
    except PRNotFoundError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


@gh_app.command("patterns")
def patterns_command(
    ctx: typer.Context,
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    workflow: str | None = typer.Option(
        None, "--workflow", help="Only include scans of this workflow file (e.g. ci.yml)."
    ),
    since: str | None = typer.Option(
        None, "--since", help="Limit errors to a time window such as 7d or 14d."
    ),
    scan: bool = typer.Option(
        False,
        "--scan",
        help="Scan up to N recent failed runs before aggregating (N defaults to 10).",
    ),
    scan_runs: int | None = typer.Argument(None, hidden=True, metavar="N"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Show repeated errors aggregated from complete cached history scans.

    Without --scan this is a cache-only read: no network and no token are used.
    With --scan [N] it first scans up to N recent failed runs (default 10).
    """
    verbose = ctx.obj.get("verbose", False)
    if since is not None:
        try:
            parse_since_days(since)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(2) from exc
    if scan_runs is not None and not scan:
        console.print("[red]Error:[/red] N must follow --scan (e.g. gh patterns --scan 20).")
        raise typer.Exit(2)
    limit = (10 if scan_runs is None else scan_runs) if scan else None
    if limit is not None and (limit < 1 or limit > _MAX_SCAN_RUNS):
        console.print(
            f"[red]Error:[/red] --scan count must be between 1 and {_MAX_SCAN_RUNS}."
        )
        raise typer.Exit(2)

    repo_str = _resolve_repo_or_exit(repo)
    try:
        if limit is not None:
            resolved_token = _resolve_token_or_exit(token)
            console.print("[dim]Authenticated as ci-context user[/dim]")
            with GitHubClient(resolved_token, repo_str) as client:
                _check_rate_limit(client)
                _apply_config_patterns()
                scan_warnings = scan_recent_failed_runs(
                    client,
                    repo_str,
                    limit,
                    workflow_file=workflow,
                    progress=lambda message: console.print(Text(message, style="dim")),
                )
                for warning in scan_warnings:
                    console.print(
                        Text(f"Warning [{warning.source}]: {warning.message}", style="yellow")
                    )
        report = aggregate_patterns(repo_str, workflow_file=workflow, since=since)
        if json_output:
            typer.echo(render_patterns_json(report))
        else:
            typer.echo(render_patterns(report, no_color=no_color))
    except typer.Exit:
        raise
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


@gh_app.command("compare")
def compare_command(
    ctx: typer.Context,
    run_a: int = typer.Argument(..., help="Baseline GitHub Actions run ID."),
    run_b: int = typer.Argument(..., help="Newer GitHub Actions run ID."),
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    attempt_a: int | None = typer.Option(None, "--attempt-a", help="Attempt number for run A."),
    attempt_b: int | None = typer.Option(None, "--attempt-b", help="Attempt number for run B."),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Compare extracted errors between two runs (new / persisting / resolved)."""
    verbose = ctx.obj.get("verbose", False)
    if attempt_a is not None and attempt_a < 1:
        console.print("[red]Error:[/red] --attempt-a must be at least 1.")
        raise typer.Exit(1)
    if attempt_b is not None and attempt_b < 1:
        console.print("[red]Error:[/red] --attempt-b must be at least 1.")
        raise typer.Exit(1)
    resolved_token, repo_str = _resolve_auth_and_repo(token, repo)
    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _check_rate_limit(client)
            _apply_config_patterns()
            run_info_a = get_run(client, repo_str, run_a, attempt=attempt_a)
            extraction_a = extract_errors_from_jobs(
                client, repo_str, get_failed_jobs(client, repo_str, run_a, attempt=attempt_a)
            )
            run_info_b = get_run(client, repo_str, run_b, attempt=attempt_b)
            extraction_b = extract_errors_from_jobs(
                client, repo_str, get_failed_jobs(client, repo_str, run_b, attempt=attempt_b)
            )
            comparison_warnings: list[ReportWarning] = []
            for label, extraction in (("A", extraction_a), ("B", extraction_b)):
                for warning in extraction.warnings:
                    comparison_warnings.append(
                        ReportWarning(
                            source=warning.source,
                            message=f"Run {label}: {warning.message}",
                        )
                    )
            cache_extraction_result(
                client, repo_str, run_info_a, extraction_a, warnings=comparison_warnings
            )
            cache_extraction_result(
                client, repo_str, run_info_b, extraction_b, warnings=comparison_warnings
            )
            comparison = build_run_comparison(
                run_info_a, extraction_a.errors, run_info_b, extraction_b.errors
            )
            comparison.warnings = comparison_warnings
            for warning in comparison.warnings:
                console.print(
                    Text(f"Warning [{warning.source}]: {warning.message}", style="yellow")
                )
            if json_output:
                typer.echo(render_comparison_json(comparison))
            else:
                typer.echo(render_comparison(comparison, no_color=no_color))
    except typer.Exit:
        raise
    except (RunNotFoundError, AttemptNotFoundError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


def _render_recent_failures(
    client: GitHubClient,
    repo_str: str,
    json_output: bool,
    no_color: bool,
    limit: int,
) -> None:
    """Fetch recent runs and emit the failed-run table (or JSON) plus trend.

    Shared by `gh recent` and `gh repo` — the only difference between them is
    how the repo string is resolved. stdout stays renderer-only: the rendered
    table+summary (or JSON object) goes to stdout via typer.echo, while all
    status/error messages live on the module-level stderr console.
    """
    # A negative limit would slice all-but-last-N below; clamp so callers can
    # never ask for a negative display window.
    limit = max(limit, 0)

    # Fetch a superset of runs so the trend window has signal even when
    # failures are sparse; limit*5 guarantees ~20% failure rate still yields
    # `limit` failed runs to display.
    runs = list_workflow_runs(
        client,
        repo_str,
        workflow_id=None,
        count=max(limit * 5, 30),
    )
    total = len(runs)
    eligible = [r for r in runs if r.conclusion in RATE_ELIGIBLE_CONCLUSIONS]
    failed = [r for r in eligible if r.conclusion in FAILURE_CONCLUSIONS]
    recent_failed = failed[:limit]

    # Recent window = first min(10, total) runs; runs come back created_at desc,
    # so the first entries are the most recent.
    recent = runs[: min(10, total)]
    recent_eligible = [
        r for r in recent if r.conclusion in RATE_ELIGIBLE_CONCLUSIONS
    ]
    overall_rate = len(failed) / len(eligible) if eligible else 0.0
    recent_rate = (
        sum(1 for r in recent_eligible if r.conclusion in FAILURE_CONCLUSIONS)
        / len(recent_eligible)
        if recent_eligible
        else 0.0
    )
    trend = compute_trend(recent_rate, overall_rate)
    overall_pct = f"{round(overall_rate * 100)}%"
    recent_pct = f"{round(recent_rate * 100)}%"

    if json_output:
        payload = {
            "repo": repo_str,
            "total_runs": total,
            "eligible_runs": len(eligible),
            "failed_runs": len(failed),
            "failure_rate": overall_pct,
            "recent_eligible_runs": len(recent_eligible),
            "recent_failure_rate": recent_pct,
            "trend": trend,
            "recent_failed_runs": [
                {
                    "id": r.id,
                    "workflow_name": r.workflow_name,
                    "event": r.event,
                    "conclusion": r.conclusion,
                    "created_at": _iso_utc(r.created_at),
                    "url": r.url,
                }
                for r in recent_failed
            ],
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    # Local Console over StringIO mirrors rich_renderer.render_report: stdout
    # carries exactly one rendered block. color_system is pinned so ambient
    # TERM=dumb / NO_COLOR cannot leak into the captured string — color here
    # is governed solely by the no_color flag (see render_report for details).
    buffer = io.StringIO()
    out_console = Console(
        file=buffer,
        force_terminal=not no_color,
        no_color=no_color,
        color_system="truecolor" if not no_color else None,
        width=100,
    )

    table = Table(title=f"Recent Failed Runs — {repo_str}", header_style="bold magenta")
    table.add_column("Run", style="cyan", no_wrap=True)
    table.add_column("Workflow")
    table.add_column("Event")
    table.add_column("Created", style="dim")
    table.add_column("URL", style="blue")
    for r in recent_failed:
        table.add_row(
            str(r.id),
            r.workflow_name,
            r.event,
            r.created_at.strftime("%Y-%m-%d %H:%M"),
            r.url,
        )
    if not recent_failed:
        table.add_row("—", "(no failed runs found)", "", "", "")
    out_console.print(table)
    out_console.print(
        Text(
            f"Failure rate: {overall_pct} overall · {recent_pct} recent · "
            f"trend: {trend} · based on {len(eligible)} completed runs",
            style="bold",
        )
    )
    typer.echo(buffer.getvalue())


@gh_app.command("recent")
def recent_command(
    ctx: typer.Context,
    repo: str | None = typer.Option(
        None, "--repo", "-r", help="Repository in owner/repo format. Auto-detected from git remote."
    ),
    limit: int = typer.Option(10, "--limit", help="Number of recent failed runs to show."),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Show recent failed runs for the current repository."""
    verbose = ctx.obj.get("verbose", False)

    try:
        resolved_token = resolve_token(token)
    except AuthError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    try:
        repo_str = resolve_repo(repo)
    except ValueError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _render_recent_failures(client, repo_str, json_output, no_color, limit)
    except Exception as e:
        console.print(f"[red]Error:[/red] {e}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None


@gh_app.command("repo")
def repo_command(
    ctx: typer.Context,
    owner_repo: str = typer.Argument(..., help="Repository in owner/repo format."),
    limit: int = typer.Option(10, "--limit", help="Number of recent failed runs to show."),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
    token: str | None = typer.Option(None, "--token", help="GitHub API token."),
) -> None:
    """Show recent failed runs for a specific repository."""
    verbose = ctx.obj.get("verbose", False)

    try:
        resolved_token = resolve_token(token)
    except AuthError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    # resolve_repo validates the positional argument and returns it unchanged
    # (raises ValueError on a malformed owner/repo string).
    try:
        repo_str = resolve_repo(owner_repo)
    except ValueError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    try:
        with GitHubClient(resolved_token, repo_str) as client:
            _render_recent_failures(client, repo_str, json_output, no_color, limit)
    except Exception as e:
        console.print(f"[red]Error:[/red] {e}")
        if verbose:
            console.print_exception()
        raise typer.Exit(1) from None
