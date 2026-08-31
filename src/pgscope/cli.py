"""Command line interface.

Exit codes are part of the contract, so a scan can gate a deployment:

* ``0`` - scan completed, nothing at or above ``--fail-on``
* ``1`` - scan completed, findings at or above ``--fail-on``
* ``2`` - the scan could not run (bad DSN, connection refused, invalid options)
"""

from __future__ import annotations

import io
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import psycopg
import typer
from rich.console import Console

from pgscope import __version__
from pgscope.config import DEFAULT_THRESHOLDS, Thresholds
from pgscope.db import collect_context, connect
from pgscope.models import ScanReport, Severity
from pgscope.registry import all_checks, select_checks
from pgscope.report import render_html, render_json, render_terminal
from pgscope.report.terminal import render_check_list
from pgscope.runner import run_scan

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Read-only PostgreSQL health and performance scanner.",
)

stdout = Console()
stderr = Console(stderr=True)


class OutputFormat(StrEnum):
    TERMINAL = "terminal"
    HTML = "html"
    JSON = "json"


class SeverityOption(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"
    NEVER = "never"

    def to_severity(self) -> Severity | None:
        if self is SeverityOption.NEVER:
            return None
        return Severity.parse(self.value)


@app.command()
def scan(
    dsn: Annotated[
        str,
        typer.Option(
            "--dsn",
            "-d",
            envvar=["PGSCOPE_DSN", "DATABASE_URL"],
            help="libpq connection string, e.g. postgresql://user@host:5432/dbname. "
            "Supply the password via PGPASSWORD or ~/.pgpass, not on the command line.",
        ),
    ] = "",
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-f", help="Output format.")
    ] = OutputFormat.TERMINAL,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Write the report to a file instead of stdout."),
    ] = None,
    only: Annotated[
        list[str] | None, typer.Option("--only", help="Run only these check ids (repeatable).")
    ] = None,
    skip: Annotated[
        list[str] | None, typer.Option("--skip", help="Skip these check ids (repeatable).")
    ] = None,
    category: Annotated[
        list[str] | None,
        typer.Option("--category", "-c", help="Limit to these categories (repeatable)."),
    ] = None,
    min_severity: Annotated[
        SeverityOption,
        typer.Option("--min-severity", help="Hide findings below this severity."),
    ] = SeverityOption.INFO,
    fail_on: Annotated[
        SeverityOption,
        typer.Option("--fail-on", help="Exit 1 when a finding reaches this severity."),
    ] = SeverityOption.HIGH,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="TOML file with a [thresholds] table."),
    ] = None,
    timeout: Annotated[
        int, typer.Option("--timeout", help="Per-statement timeout in milliseconds.")
    ] = 15_000,
    connect_timeout: Annotated[
        int, typer.Option("--connect-timeout", help="Connection timeout in seconds.")
    ] = 10,
    include_expensive: Annotated[
        bool,
        typer.Option("--include-expensive", help="Also run checks that read table data."),
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress output on stderr.")
    ] = False,
) -> None:
    """Scan a database and report what needs attention."""
    if not dsn:
        stderr.print(
            "[red]No connection string.[/red] Pass --dsn or set PGSCOPE_DSN / DATABASE_URL."
        )
        raise typer.Exit(EXIT_ERROR)

    thresholds = _load_thresholds(config)
    checks = _select(only or [], skip or [], category or [], include_expensive)
    if not checks:
        stderr.print("[red]No checks selected.[/red] Review --only / --skip / --category.")
        raise typer.Exit(EXIT_ERROR)

    report = _run(dsn, checks, thresholds, timeout, connect_timeout, quiet)
    _emit(report, output_format, output, min_severity.to_severity() or Severity.INFO)

    threshold = fail_on.to_severity()
    if threshold is not None and any(f.severity >= threshold for f in report.findings):
        raise typer.Exit(EXIT_FINDINGS)


@app.command(name="checks")
def list_checks() -> None:
    """List every available check and what it requires."""
    render_check_list(all_checks(), stdout)


@app.command()
def version() -> None:
    """Print the pgscope version."""
    stdout.print(f"pgscope {__version__}")


def _load_thresholds(config: Path | None) -> Thresholds:
    if config is None:
        return DEFAULT_THRESHOLDS
    try:
        return Thresholds.from_toml(config)
    except (OSError, ValueError) as exc:
        stderr.print(f"[red]Invalid config:[/red] {exc}")
        raise typer.Exit(EXIT_ERROR) from exc


def _select(
    only: list[str], skip: list[str], category: list[str], include_expensive: bool
) -> list[Any]:
    try:
        return select_checks(
            only=only, skip=skip, categories=category, include_expensive=include_expensive
        )
    except KeyError as exc:
        stderr.print(f"[red]{exc.args[0]}[/red]")
        stderr.print("Run [bold]pgscope checks[/bold] to see valid ids.")
        raise typer.Exit(EXIT_ERROR) from exc


def _run(
    dsn: str,
    checks: list[Any],
    thresholds: Thresholds,
    timeout: int,
    connect_timeout: int,
    quiet: bool,
) -> ScanReport:
    def progress(check: Any, result: Any) -> None:
        stderr.print(f"[bright_black]{result.status:>8}[/bright_black]  {check.meta.id}")

    try:
        with connect(
            dsn, statement_timeout_ms=timeout, connect_timeout_s=connect_timeout
        ) as conn:
            ctx = collect_context(conn)
            return run_scan(
                conn,
                checks,
                ctx,
                thresholds,
                host=_host_of(conn),
                on_result=None if quiet else progress,
            )
    except psycopg.OperationalError as exc:
        stderr.print(f"[red]Cannot connect:[/red] {' '.join(str(exc).split())}")
        raise typer.Exit(EXIT_ERROR) from exc


def _host_of(conn: psycopg.Connection[Any]) -> str:
    info = conn.info
    host = info.host or "local"
    return f"{host}:{info.port}" if info.port else host


def _emit(
    report: ScanReport,
    output_format: OutputFormat,
    output: Path | None,
    min_severity: Severity,
) -> None:
    if output_format is OutputFormat.TERMINAL:
        if output is None:
            render_terminal(report, stdout, min_severity=min_severity)
            return
        recorder = Console(record=True, width=120, file=io.StringIO())
        render_terminal(report, recorder, min_severity=min_severity)
        text = recorder.export_text()
    elif output_format is OutputFormat.HTML:
        text = render_html(report)
    else:
        text = render_json(report)

    if output is None:
        sys.stdout.write(text + "\n")
        return

    output.write_text(text, encoding="utf-8")
    stderr.print(f"[green]Report written to[/green] {output}")


if __name__ == "__main__":  # pragma: no cover
    app()
