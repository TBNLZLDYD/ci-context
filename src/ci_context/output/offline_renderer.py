"""Terminal renderer for offline log analysis — only offline-available data."""

from __future__ import annotations

import io

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from ci_context.analysis.fingerprint import compute_fingerprint
from ci_context.models import OfflineReport


def render_offline_report(
    report: OfflineReport,
    *,
    no_color: bool = False,
    error_lines: int = 5,
) -> str:
    """Render an offline report without GitHub context stubs or sections."""
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        force_terminal=not no_color,
        no_color=no_color,
        color_system="truecolor" if not no_color else None,
        width=100,
    )
    console.print(
        Panel(
            Text(f"Offline Log Analysis — {report.source}", style="bold cyan"),
            title="Offline Mode",
            border_style="cyan",
        )
    )
    console.print(
        Text(
            f"Encoding: {report.encoding} · Language: {report.language or 'all'}",
            style="dim",
        )
    )
    console.print()
    console.print(
        Text(
            f"Extracted Errors ({len(report.errors)} found)",
            style="bold underline",
        )
    )
    if not report.errors:
        console.print(Text("No known error patterns matched this log.", style="yellow"))
        return buffer.getvalue()
    for index, error in enumerate(report.errors):
        if index:
            console.print()
        line = Text()
        line.append(f"[{error.confidence}] ", style="bold yellow")
        line.append(error.error_type, style="bold red")
        line.append(" - ")
        line.append(error.message)
        console.print(line)
        if error.file_location:
            console.print(Text(f"  File: {error.file_location}"))
        console.print(Text(f"  Occurrence: {error.occurrence_count}", style="dim"))
        console.print(Text(f"  Fingerprint: {compute_fingerprint(error)}", style="dim"))
        if error_lines > 0:
            for raw in error.raw_lines[:error_lines]:
                console.print(Text(f"    {raw}", style="dim"))
    return buffer.getvalue()
