"""Terminal renderers for cache trends and run-to-run comparisons."""

from __future__ import annotations

import io

from rich.console import Console
from rich.table import Table
from rich.text import Text

from ci_context.models import CompareError, PatternReport, RunComparison


def _console(no_color: bool) -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        force_terminal=not no_color,
        no_color=no_color,
        color_system="truecolor" if not no_color else None,
        width=180,
    )
    return console, buffer


def render_patterns(report: PatternReport, *, no_color: bool = False) -> str:
    """Render the coverage-first repeated-error view."""
    console, buffer = _console(no_color)
    console.print(
        Text(f"Repeated Error Patterns — {report.repo}", style="bold magenta")
    )
    coverage = report.coverage
    window = (
        f"{coverage.occurrence_time_start} → {coverage.occurrence_time_end}"
        if coverage.occurrence_time_start
        else "none"
    )
    scan_window = (
        f"{coverage.scan_time_start} → {coverage.scan_time_end}"
        if coverage.scan_time_start
        else "none"
    )
    filters = []
    if report.workflow:
        filters.append(f"workflow={report.workflow}")
    if report.since:
        filters.append(f"since={report.since}")
    filter_text = f" · filters: {', '.join(filters)}" if filters else ""
    console.print(
        Text(
            f"Coverage: {coverage.complete_scans} complete cached scan(s) · "
            f"scan window: {scan_window} · error window: {window}{filter_text}",
            style="dim",
        )
    )
    if not report.patterns:
        console.print(Text(report.message, style="yellow"))
        return buffer.getvalue()

    table = Table(header_style="bold", show_lines=False)
    table.add_column("Count", justify="right", style="bold")
    table.add_column("Runs", justify="right")
    table.add_column("Error type")
    table.add_column("Normalized message")
    table.add_column("First seen", style="dim")
    table.add_column("Last seen", style="dim")
    table.add_column("Latest run", justify="right")
    table.add_column("Fingerprint", style="cyan", no_wrap=True)
    for pattern in report.patterns:
        table.add_row(
            str(pattern.occurrence_count),
            str(pattern.run_count),
            pattern.error_type,
            pattern.normalized_message,
            pattern.first_seen,
            pattern.last_seen,
            str(pattern.latest_run_id),
            pattern.fingerprint,
        )
    console.print(table)
    console.print(
        Text(
            "Counts are one per (run, attempt, fingerprint); only complete cached scans count.",
            style="dim",
        )
    )
    return buffer.getvalue()


def _print_compare_error(console: Console, prefix: str, error: CompareError) -> None:
    line = Text(prefix)
    line.append(error.error_type, style="bold red")
    line.append(" — ")
    line.append(error.message)
    console.print(line)
    details = [f"fingerprint {error.fingerprint}"]
    if error.file_location:
        details.append(f"file {error.file_location}")
    if error.step_name:
        details.append(f"step {error.step_name}")
    if error.occurrence_count != 1:
        details.append(f"occurrences {error.occurrence_count}")
    console.print(Text("  " + " · ".join(details), style="dim"))


def render_comparison(comparison: RunComparison, *, no_color: bool = False) -> str:
    """Render new / persisting / resolved sections for two run attempts."""
    console, buffer = _console(no_color)
    a, b = comparison.run_a, comparison.run_b
    console.print(
        Text(
            f"Run Comparison — A #{a.id} attempt {a.attempt} ({a.workflow_name}) "
            f"→ B #{b.id} attempt {b.attempt} ({b.workflow_name})",
            style="bold magenta",
        )
    )
    console.print(Text(f"A: {a.url}", style="dim"))
    console.print(Text(f"B: {b.url}", style="dim"))
    for warning in comparison.warnings:
        console.print(
            Text(f"Warning [{warning.source}]: {warning.message}", style="yellow")
        )

    console.print()
    console.print(Text(f"New (only in B) ({len(comparison.new)})", style="bold underline"))
    if not comparison.new:
        console.print(Text("(none)", style="dim"))
    for error in comparison.new:
        _print_compare_error(console, "", error)

    console.print()
    console.print(
        Text(
            f"Persisting (A and B) ({len(comparison.persisting)})",
            style="bold underline",
        )
    )
    if not comparison.persisting:
        console.print(Text("(none)", style="dim"))
    for entry in comparison.persisting:
        if entry.match_type == "exact":
            prefix = "[exact] "
        else:
            prefix = f"[similar {entry.similarity * 100:.1f}%] "
        _print_compare_error(console, prefix, entry.b)
        if entry.match_type == "similar":
            console.print(
                Text(
                    f"  matched A fingerprint {entry.a.fingerprint}: {entry.a.message}",
                    style="dim",
                )
            )

    console.print()
    console.print(
        Text(f"Resolved (only in A) ({len(comparison.resolved)})", style="bold underline")
    )
    if not comparison.resolved:
        console.print(Text("(none)", style="dim"))
    for error in comparison.resolved:
        _print_compare_error(console, "", error)
    return buffer.getvalue()
