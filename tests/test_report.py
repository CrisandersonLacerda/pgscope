"""Renderer behaviour, including the markup-escaping regressions."""

from __future__ import annotations

import json
import re

from rich.console import Console

from pgscope.models import (
    Category,
    CheckMeta,
    CheckResult,
    CheckStatus,
    Finding,
    ScanReport,
    ServerContext,
    Severity,
)
from pgscope.report import render_html, render_json, render_terminal


def _report_with(finding: Finding, context: ServerContext) -> ScanReport:
    meta = CheckMeta(
        id=finding.check_id,
        title="A check",
        category=Category.INDEXES,
        description="d",
        rationale="r",
    )
    return ScanReport(
        context=context,
        results=[CheckResult(meta=meta, status=CheckStatus.FINDINGS, findings=[finding])],
        started_at="2026-01-01T00:00:00+00:00",
        duration_ms=1.0,
    )


def _render(report: ScanReport, **kwargs: object) -> str:
    console = Console(record=True, width=200, no_color=True)
    render_terminal(report, console, **kwargs)  # type: ignore[arg-type]
    return console.export_text()


class TestTerminal:
    def test_square_brackets_in_evidence_are_not_eaten_as_markup(
        self, context: ServerContext
    ) -> None:
        finding = Finding(
            check_id="duplicate_indexes",
            severity=Severity.MEDIUM,
            title="Duplicates",
            detail="d",
            evidence=({"indexes": "customers_pkey [unique] [constraint], idx_dup"},),
        )
        output = _render(_report_with(finding, context))
        assert "[unique]" in output
        assert "[constraint]" in output

    def test_brackets_in_the_detail_line_survive(self, context: ServerContext) -> None:
        finding = Finding("c", Severity.LOW, "t", "array is int[] not text[]")
        assert "int[]" in _render(_report_with(finding, context))

    def test_min_severity_hides_lower_findings(self, context: ServerContext) -> None:
        finding = Finding("c", Severity.LOW, "A low finding", "d")
        assert "A low finding" in _render(_report_with(finding, context))
        assert "A low finding" not in _render(
            _report_with(finding, context), min_severity=Severity.HIGH
        )

    def test_a_clean_scan_says_so(self, context: ServerContext) -> None:
        report = ScanReport(context=context, results=[], started_at="t", duration_ms=1.0)
        assert "No findings" in _render(report)

    def test_header_shows_server_and_database(self, report: ScanReport) -> None:
        output = _render(report)
        assert "appdb" in output
        assert "localhost:5432" in output

    def test_skipped_checks_are_listed_with_the_reason(self, report: ScanReport) -> None:
        output = _render(report)
        assert "skipped_check" in output
        assert "missing extension: pgstattuple" in output

    def test_evidence_rows_are_capped_and_the_rest_counted(
        self, context: ServerContext
    ) -> None:
        finding = Finding(
            check_id="c",
            severity=Severity.MEDIUM,
            title="t",
            detail="d",
            evidence=tuple({"n": i} for i in range(25)),
        )
        output = _render(_report_with(finding, context))
        assert "... 15 more" in output

    def test_remediation_is_shown(self, report: ScanReport) -> None:
        assert "Run this to fix it." in _render(report)


class TestJson:
    def test_is_valid_json_with_the_expected_shape(self, report: ScanReport) -> None:
        data = json.loads(render_json(report))
        assert data["server"]["database"] == "appdb"
        assert data["summary"]["high"] == 1
        assert data["checks"][0]["findings"][0]["severity"] == "high"

    def test_non_serialisable_values_fall_back_to_text(self, context: ServerContext) -> None:
        from decimal import Decimal

        finding = Finding("c", Severity.LOW, "t", "d", evidence=({"n": Decimal("1.5")},))
        data = json.loads(render_json(_report_with(finding, context)))
        assert data["checks"][0]["findings"][0]["evidence"][0]["n"] == "1.5"

    def test_compact_mode_has_no_newlines(self, report: ScanReport) -> None:
        assert "\n" not in render_json(report, indent=None)


class TestHtml:
    def test_is_a_standalone_document(self, report: ScanReport) -> None:
        html = render_html(report)
        assert html.startswith("<!doctype html>")
        assert html.rstrip().endswith("</html>")
        assert "<style>" in html

    def test_has_no_external_references(self, report: ScanReport) -> None:
        html = render_html(report)
        assert "http://" not in html
        assert "https://" not in html
        assert "<script" not in html

    def test_supports_both_colour_schemes(self, report: ScanReport) -> None:
        assert "prefers-color-scheme: dark" in render_html(report)

    def test_escapes_html_in_evidence(self, context: ServerContext) -> None:
        finding = Finding(
            check_id="c",
            severity=Severity.HIGH,
            title="t",
            detail="d",
            evidence=({"query": "SELECT * FROM t WHERE a < 1 AND b > 2 -- <script>x</script>"},),
        )
        html = render_html(_report_with(finding, context))
        assert "<script>x</script>" not in html
        assert "&lt;script&gt;" in html

    def test_escapes_html_in_the_title(self, context: ServerContext) -> None:
        finding = Finding("c", Severity.HIGH, "<b>bold</b>", "d")
        assert "<b>bold</b>" not in render_html(_report_with(finding, context))

    def test_findings_are_grouped_by_category(self, report: ScanReport) -> None:
        assert re.search(r"<h2>performance</h2>", render_html(report))

    def test_skipped_checks_appear_in_the_not_run_section(self, report: ScanReport) -> None:
        html = render_html(report)
        assert "not run" in html
        assert "missing extension: pgstattuple" in html

    def test_a_clean_scan_renders_a_no_findings_card(self, context: ServerContext) -> None:
        clean = ScanReport(context=context, results=[], started_at="t", duration_ms=1.0)
        assert "No findings" in render_html(clean)
