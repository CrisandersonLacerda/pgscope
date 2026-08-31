"""Terminal rendering.

The layout answers three questions in order: is anything on fire, what exactly,
and what should I run. Evidence tables get truncated on screen; the full data is
always there in the JSON and HTML outputs.
"""

from __future__ import annotations

from typing import Any

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from pgscope.models import CheckStatus, ScanReport, Severity

SEVERITY_STYLE: dict[Severity, str] = {
    Severity.CRITICAL: "bold white on red",
    Severity.HIGH: "bold red",
    Severity.MEDIUM: "bold yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "dim",
}

SEVERITY_COLOR: dict[Severity, str] = {
    Severity.CRITICAL: "red",
    Severity.HIGH: "red",
    Severity.MEDIUM: "yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "bright_black",
}

MAX_EVIDENCE_ROWS = 10
MAX_CELL_WIDTH = 60


def render_terminal(
    report: ScanReport,
    console: Console,
    *,
    min_severity: Severity = Severity.INFO,
    show_evidence: bool = True,
) -> None:
    """Print a full scan report to ``console``."""
    _print_header(report, console)

    shown = 0
    for result in report.results:
        findings = [f for f in result.findings if f.severity >= min_severity]
        if not findings:
            continue
        shown += 1
        console.print()
        console.print(
            Text.assemble(
                (f"{result.meta.category.upper()} ", "bright_black"),
                (result.meta.title, "bold"),
                (f"  [{result.meta.id}]", "bright_black"),
            )
        )
        for finding in findings:
            console.print(_finding_panel(finding, show_evidence))

    if shown == 0:
        console.print()
        console.print(
            Panel(
                "No findings at or above the selected severity.",
                border_style="green",
                title="clean",
            )
        )

    _print_footer(report, console, min_severity)


def _print_header(report: ScanReport, console: Console) -> None:
    ctx = report.context
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bright_black")
    table.add_column()
    table.add_row("server", ctx.server_version)
    table.add_row("database", f"{ctx.database}{f' @ {report.host}' if report.host else ''}")
    table.add_row("extensions", ", ".join(sorted(ctx.extensions)) or "none")
    table.add_row("started", report.started_at)
    console.print(Panel(table, title="pgscope", border_style="blue", expand=False))


def _finding_panel(finding: Any, show_evidence: bool) -> Panel:
    body: list[Any] = [Text(finding.detail)]

    if show_evidence and finding.evidence:
        body.append(Text(""))
        body.append(_evidence_table(finding.evidence))

    if finding.remediation:
        body.append(Text(""))
        body.append(Text.assemble(("fix  ", "bold green"), (finding.remediation, "green")))

    return Panel(
        Group(*body),
        title=Text.assemble(
            (f" {finding.severity.name} ", SEVERITY_STYLE[finding.severity]),
            (f" {finding.title}", "bold"),
        ),
        title_align="left",
        border_style=SEVERITY_COLOR[finding.severity],
        padding=(0, 1),
    )


def _evidence_table(evidence: tuple[dict[str, Any], ...]) -> Table:
    columns: list[str] = []
    for row in evidence:
        for key in row:
            if key not in columns:
                columns.append(key)

    table = Table(box=None, pad_edge=False, header_style="bold bright_black", show_edge=False)
    for column in columns:
        table.add_column(column, overflow="fold", max_width=MAX_CELL_WIDTH)

    for row in evidence[:MAX_EVIDENCE_ROWS]:
        # Text(), not str: evidence carries SQL and index names full of square
        # brackets, which rich would otherwise swallow as console markup.
        table.add_row(*[Text(_cell(row.get(column))) for column in columns])

    if len(evidence) > MAX_EVIDENCE_ROWS:
        hidden = len(evidence) - MAX_EVIDENCE_ROWS
        first = Text(f"... {hidden} more", style="bright_black")
        table.add_row(first, *[Text("") for _ in columns[1:]])
    return table


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _print_footer(report: ScanReport, console: Console, min_severity: Severity) -> None:
    counts = report.counts_by_severity()
    summary = Table.grid(padding=(0, 2))
    summary.add_column()
    for severity in sorted(Severity, reverse=True):
        count = counts[severity]
        style = SEVERITY_COLOR[severity] if count else "bright_black"
        summary.add_row(Text(f"{severity.name.lower():>8}  {count}", style=style))

    statuses = dict.fromkeys(CheckStatus, 0)
    for result in report.results:
        statuses[result.status] += 1

    meta = Text.assemble(
        (f"{len(report.results)} checks", "bold"),
        (f" - {statuses[CheckStatus.SKIPPED]} skipped", "bright_black"),
        (f", {statuses[CheckStatus.ERROR]} failed" if statuses[CheckStatus.ERROR] else "", "red"),
        (f" in {report.duration_ms / 1000:.2f}s", "bright_black"),
    )
    console.print()
    console.print(Panel(Group(summary, Text(""), meta), title="summary", border_style="blue",
                        expand=False))

    skipped = [r for r in report.results if r.status is CheckStatus.SKIPPED]
    if skipped:
        console.print()
        console.print(Text("skipped checks", style="bold bright_black"))
        for result in skipped:
            console.print(
                Text.assemble(
                    (f"  {result.meta.id:<24}", "bright_black"),
                    (result.skip_reason or "", "bright_black"),
                )
            )

    failed = [r for r in report.results if r.status is CheckStatus.ERROR]
    for result in failed:
        console.print(Text(f"  {result.meta.id}: {result.error}", style="red"))


def render_check_list(checks: list[Any], console: Console) -> None:
    """Print the catalogue of available checks."""
    table = Table(title="available checks", header_style="bold", expand=True)
    table.add_column("id", style="bold")
    table.add_column("category")
    table.add_column("description", overflow="fold")
    table.add_column("requires", overflow="fold", style="bright_black")

    for check in checks:
        requires: list[str] = list(check.meta.requires_extensions)
        if check.meta.min_server_version > 100000:
            requires.append(f"pg{check.meta.min_server_version // 10000}+")
        if check.meta.expensive:
            requires.append("opt-in")
        table.add_row(
            Text(check.meta.id),
            Text(str(check.meta.category)),
            Text(check.meta.description),
            Text(", ".join(requires) or "-"),
        )
    console.print(table)
