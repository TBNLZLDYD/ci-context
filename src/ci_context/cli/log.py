"""`ci-context log` — analyze a local log file or stdin without GitHub."""

from __future__ import annotations

import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.text import Text
from typer._click.core import Context
from typer._click.exceptions import UsageError
from typer.core import TyperCommand

from ci_context.analysis.extractor import _MAX_RAW_LINES
from ci_context.analysis.patterns import apply_user_patterns
from ci_context.config import load_config
from ci_context.offline import OfflineLogError, analyze_offline
from ci_context.output.json_renderer import render_offline_json
from ci_context.output.offline_renderer import render_offline_report


class LogCommand(TyperCommand):
    """Offline log command whose parser errors use exit 1 per FR-3.6."""

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except UsageError as exc:
            # Click defaults usage errors to exit 2; FR-3.6 requires 1 for
            # `log` (missing PATH, bad --error-lines, unknown option).
            exc.exit_code = 1
            raise


def _read_log_bytes(path: str) -> bytes:
    if path == "-":
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        data = stream.read()
        return data.encode("utf-8") if isinstance(data, str) else bytes(data)
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise OfflineLogError(f"Cannot read log file {path!r}: {exc}") from exc


def _apply_config_patterns(console: Console) -> None:
    config = load_config()
    apply_user_patterns(config.patterns)
    for warning in config.warnings:
        console.print(Text(f"Warning [config]: {warning}", style="yellow"))


def log_command(
    ctx: typer.Context,
    path: str = typer.Argument(..., metavar="PATH", help="Local log file, or - to read stdin."),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON."),
    encoding: str = typer.Option("utf-8", "--encoding", help="Log text encoding."),
    language: str | None = typer.Option(
        None, "--language", help="Restrict extraction to one language (e.g. python, rust)."
    ),
    error_lines: int = typer.Option(
        5, "--error-lines", help=f"Raw log lines per error (max {_MAX_RAW_LINES})."
    ),
    no_color: bool = typer.Option(False, "--no-color", help="Disable colored output."),
) -> None:
    """Analyze a local log file completely offline (no network, no token, no cache)."""
    verbose = bool(ctx.obj.get("verbose", False)) if ctx.obj else False
    # A local Console keeps --no-color authoritative even on a real terminal;
    # a module-level Console would decide color before the flag is parsed.
    error_console = Console(stderr=True, no_color=no_color)
    try:
        _apply_config_patterns(error_console)
        data = _read_log_bytes(path)
        report = analyze_offline(
            data,
            source="stdin" if path == "-" else path,
            encoding=encoding,
            language=language,
        )
        if json_output:
            typer.echo(render_offline_json(report))
        else:
            clamped_lines = max(0, min(error_lines, _MAX_RAW_LINES))
            typer.echo(
                render_offline_report(
                    report, no_color=no_color, error_lines=clamped_lines
                ),
                # typer.echo strips ANSI when stdout is not a TTY; the renderer
                # already decided color from --no-color, so preserve its output.
                color=not no_color,
            )
    except OfflineLogError as exc:
        error_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc
    except Exception as exc:
        error_console.print(f"[red]Error:[/red] {exc}")
        if verbose:
            error_console.print_exception()
        raise typer.Exit(1) from None
