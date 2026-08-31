"""Self-contained HTML report.

No template engine and no external assets: the output is a single file that can
be attached to a ticket or opened from a share without a web server. It follows
the reader's light or dark preference.
"""

from __future__ import annotations

from html import escape
from typing import Any

from pgscope.models import CheckStatus, ScanReport, Severity

_STYLE = """
:root {
  color-scheme: light dark;
  --bg: #ffffff; --fg: #16181d; --muted: #6b7280; --line: #e5e7eb;
  --card: #ffffff; --shadow: 0 1px 2px rgba(16,24,40,.06), 0 1px 3px rgba(16,24,40,.10);
  --critical: #b42318; --high: #d92d20; --medium: #b54708; --low: #175cd3; --info: #667085;
  --ok: #067647;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1115; --fg: #e6e8ec; --muted: #9aa3b2; --line: #232833;
    --card: #151922; --shadow: none;
    --critical: #ff6b5e; --high: #f97066; --medium: #fdb022; --low: #84caff; --info: #98a2b3;
    --ok: #47cd89;
  }
}
* { box-sizing: border-box; }
body { margin: 0; padding: 2rem 1.25rem 4rem; background: var(--bg); color: var(--fg);
  font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 1080px; margin: 0 auto; }
h1 { font-size: 1.5rem; margin: 0 0 .25rem; letter-spacing: -.01em; }
h2 { font-size: 1.05rem; margin: 2.5rem 0 .75rem; text-transform: uppercase;
  letter-spacing: .08em; color: var(--muted); font-weight: 600; }
.sub { color: var(--muted); margin: 0 0 1.5rem; font-size: .9rem; }
.meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: .75rem; margin-bottom: 1.5rem; }
.meta div { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
  padding: .7rem .85rem; box-shadow: var(--shadow); }
.meta span { display: block; color: var(--muted); font-size: .72rem;
  text-transform: uppercase; letter-spacing: .07em; margin-bottom: .2rem; }
.meta strong { font-weight: 600; word-break: break-word; font-size: .9rem; }
.tally { display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: 1rem; }
.pill { border: 1px solid var(--line); border-radius: 999px; padding: .3rem .8rem;
  font-size: .8rem; font-weight: 600; background: var(--card); }
.pill.zero { color: var(--muted); font-weight: 400; }
.finding { background: var(--card); border: 1px solid var(--line); border-left-width: 4px;
  border-radius: 10px; padding: 1rem 1.15rem; margin-bottom: .9rem; box-shadow: var(--shadow); }
.finding header { display: flex; align-items: baseline; gap: .6rem; flex-wrap: wrap; }
.finding h3 { margin: 0; font-size: 1rem; font-weight: 650; }
.tag { font-size: .68rem; letter-spacing: .08em; text-transform: uppercase; font-weight: 700; }
.cid { color: var(--muted); font-size: .75rem; font-family: ui-monospace, monospace; }
.detail { margin: .5rem 0 0; color: var(--fg); }
.fix { margin-top: .75rem; padding: .6rem .75rem; border-radius: 8px;
  background: color-mix(in srgb, var(--ok) 10%, transparent); border: 1px solid
  color-mix(in srgb, var(--ok) 35%, transparent); font-size: .9rem; }
.fix b { color: var(--ok); text-transform: uppercase; font-size: .7rem;
  letter-spacing: .08em; display: block; margin-bottom: .2rem; }
.scroll { overflow-x: auto; margin-top: .85rem; border: 1px solid var(--line);
  border-radius: 8px; }
table { border-collapse: collapse; width: 100%; font-size: .82rem; }
th, td { text-align: left; padding: .45rem .65rem; border-bottom: 1px solid var(--line);
  white-space: nowrap; vertical-align: top; }
td.wrap { white-space: normal; min-width: 22rem; font-family: ui-monospace, monospace;
  font-size: .78rem; }
th { color: var(--muted); font-weight: 600; text-transform: uppercase;
  font-size: .68rem; letter-spacing: .06em; }
tbody tr:last-child td { border-bottom: none; }
.severity-critical { border-left-color: var(--critical); } .tag.critical { color: var(--critical); }
.severity-high { border-left-color: var(--high); } .tag.high { color: var(--high); }
.severity-medium { border-left-color: var(--medium); } .tag.medium { color: var(--medium); }
.severity-low { border-left-color: var(--low); } .tag.low { color: var(--low); }
.severity-info { border-left-color: var(--info); } .tag.info { color: var(--info); }
.notes { font-size: .85rem; color: var(--muted); }
.notes code { font-family: ui-monospace, monospace; }
footer { margin-top: 3rem; padding-top: 1rem; border-top: 1px solid var(--line);
  color: var(--muted); font-size: .8rem; }
"""

_LONG_CELL_KEYS = frozenset(
    {"query", "definition", "blocked_query", "blocking_query", "last_query", "suggested"}
)


def render_html(report: ScanReport) -> str:
    """Render a scan report as one standalone HTML document."""
    from pgscope import __version__

    ctx = report.context
    counts = report.counts_by_severity()
    worst = report.worst_severity

    parts: list[str] = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>pgscope - {escape(ctx.database)}</title>",
        f"<style>{_STYLE}</style></head><body><main>",
        f"<h1>pgscope report - {escape(ctx.database)}</h1>",
        f'<p class="sub">{escape(ctx.server_version)} &middot; scanned {escape(report.started_at)}'
        f" &middot; {report.duration_ms / 1000:.2f}s</p>",
        _meta_block(report),
        _tally_block(counts, worst),
    ]

    findings_by_category: dict[str, list[Any]] = {}
    for result in report.results:
        if result.findings:
            findings_by_category.setdefault(str(result.meta.category), []).extend(result.findings)

    if not report.findings:
        parts.append('<div class="finding severity-info"><header><h3>No findings</h3></header>'
                     '<p class="detail">Every check that ran came back clean.</p></div>')

    for category, findings in findings_by_category.items():
        parts.append(f"<h2>{escape(category)}</h2>")
        for finding in sorted(findings, key=lambda f: -f.severity):
            parts.append(_finding_block(finding))

    parts.append(_skipped_block(report))
    parts.append(
        f'<footer>Generated by pgscope {escape(__version__)}. '
        "All checks are read-only; nothing in this report was modified on the server."
        "</footer></main></body></html>"
    )
    return "\n".join(parts)


def _meta_block(report: ScanReport) -> str:
    ctx = report.context
    cells = {
        "host": report.host or "(local)",
        "database": ctx.database,
        "server version": ctx.version_text,
        "extensions": ", ".join(sorted(ctx.extensions)) or "none",
        "checks run": str(sum(1 for r in report.results if r.status is not CheckStatus.SKIPPED)),
        "privileges": "superuser" if ctx.is_superuser else (
            "pg_monitor" if ctx.has_monitor_role else "standard"
        ),
    }
    inner = "".join(
        f"<div><span>{escape(label)}</span><strong>{escape(value)}</strong></div>"
        for label, value in cells.items()
    )
    return f'<div class="meta">{inner}</div>'


def _tally_block(counts: dict[Severity, int], worst: Severity | None) -> str:
    pills = []
    for severity in sorted(Severity, reverse=True):
        count = counts[severity]
        klass = "pill" if count else "pill zero"
        style = f' style="color: var(--{severity.name.lower()})"' if count else ""
        pills.append(f'<span class="{klass}"{style}>{severity.name.lower()}: {count}</span>')
    headline = (
        '<span class="pill" style="color: var(--ok)">worst: none</span>'
        if worst is None
        else f'<span class="pill" style="color: var(--{worst.name.lower()})">'
        f"worst: {worst.name.lower()}</span>"
    )
    return f'<div class="tally">{headline}{"".join(pills)}</div>'


def _finding_block(finding: Any) -> str:
    level = finding.severity.name.lower()
    html = [
        f'<div class="finding severity-{level}"><header>',
        f'<span class="tag {level}">{level}</span>',
        f"<h3>{escape(finding.title)}</h3>",
        f'<span class="cid">{escape(finding.check_id)}</span></header>',
        f'<p class="detail">{escape(finding.detail)}</p>',
    ]
    if finding.evidence:
        html.append(_evidence_table(finding.evidence))
    if finding.remediation:
        html.append(f'<div class="fix"><b>remediation</b>{escape(finding.remediation)}</div>')
    html.append("</div>")
    return "".join(html)


def _evidence_table(evidence: tuple[dict[str, Any], ...]) -> str:
    columns: list[str] = []
    for row in evidence:
        for key in row:
            if key not in columns:
                columns.append(key)

    head = "".join(f"<th>{escape(col.replace('_', ' '))}</th>" for col in columns)
    body = []
    for row in evidence:
        cells = []
        for col in columns:
            klass = ' class="wrap"' if col in _LONG_CELL_KEYS else ""
            cells.append(f"<td{klass}>{escape(_cell(row.get(col)))}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _skipped_block(report: ScanReport) -> str:
    skipped = [r for r in report.results if r.status is CheckStatus.SKIPPED]
    failed = [r for r in report.results if r.status is CheckStatus.ERROR]
    if not skipped and not failed:
        return ""

    rows = [
        f"<tr><td><code>{escape(r.meta.id)}</code></td><td>skipped</td>"
        f"<td class='wrap'>{escape(r.skip_reason or '')}</td></tr>"
        for r in skipped
    ]
    rows += [
        f"<tr><td><code>{escape(r.meta.id)}</code></td><td>error</td>"
        f"<td class='wrap'>{escape(r.error or '')}</td></tr>"
        for r in failed
    ]
    return (
        '<h2>not run</h2><div class="scroll"><table><thead><tr><th>check</th>'
        f"<th>status</th><th>reason</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )
