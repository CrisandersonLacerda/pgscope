"""Model behaviour: severity ordering, aggregation and serialisation."""

from __future__ import annotations

import pytest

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


class TestSeverity:
    def test_orders_from_info_to_critical(self) -> None:
        assert Severity.INFO < Severity.LOW < Severity.MEDIUM < Severity.HIGH < Severity.CRITICAL

    @pytest.mark.parametrize(
        ("text", "expected"),
        [("high", Severity.HIGH), ("HIGH", Severity.HIGH), (" critical ", Severity.CRITICAL)],
    )
    def test_parse_is_case_and_space_insensitive(self, text: str, expected: Severity) -> None:
        assert Severity.parse(text) is expected

    def test_parse_rejects_unknown_names(self) -> None:
        with pytest.raises(ValueError, match="unknown severity"):
            Severity.parse("catastrophic")


class TestFinding:
    def test_to_dict_lowercases_severity_and_copies_evidence(self, finding: Finding) -> None:
        data = finding.to_dict()
        assert data["severity"] == "high"
        assert data["check_id"] == "demo_check"
        assert data["evidence"][0]["table"] == "public.orders"
        assert isinstance(data["evidence"], list)

    def test_evidence_is_immutable(self, finding: Finding) -> None:
        assert isinstance(finding.evidence, tuple)


class TestCheckResult:
    def test_max_severity_is_none_without_findings(self, meta: CheckMeta) -> None:
        result = CheckResult(meta=meta, status=CheckStatus.OK)
        assert result.max_severity is None

    def test_max_severity_picks_the_worst(self, meta: CheckMeta) -> None:
        result = CheckResult(
            meta=meta,
            status=CheckStatus.FINDINGS,
            findings=[
                Finding("a", Severity.LOW, "t", "d"),
                Finding("a", Severity.CRITICAL, "t", "d"),
                Finding("a", Severity.MEDIUM, "t", "d"),
            ],
        )
        assert result.max_severity is Severity.CRITICAL


class TestServerContext:
    def test_version_text_is_major_minor(self, context: ServerContext) -> None:
        assert context.version_text == "16.4"

    def test_setting_int_falls_back_on_missing_and_unparsable(
        self, context: ServerContext
    ) -> None:
        assert context.setting_int("block_size") == 8192
        assert context.setting_int("does_not_exist", 7) == 7
        assert context.setting_int("autovacuum", 3) == 3  # "on" is not an int

    def test_monitor_role_grants_activity_visibility(self, context: ServerContext) -> None:
        assert context.can_read_all_activity is True

    def test_plain_user_cannot_read_all_activity(self, context: ServerContext) -> None:
        plain = ServerContext(
            database=context.database,
            server_version_num=context.server_version_num,
            server_version=context.server_version,
            extensions=context.extensions,
            settings=context.settings,
            is_superuser=False,
            has_monitor_role=False,
        )
        assert plain.can_read_all_activity is False


class TestScanReport:
    def test_counts_cover_every_severity(self, report: ScanReport) -> None:
        counts = report.counts_by_severity()
        assert set(counts) == set(Severity)
        assert counts[Severity.HIGH] == 1
        assert counts[Severity.LOW] == 0

    def test_worst_severity_reflects_findings(self, report: ScanReport) -> None:
        assert report.worst_severity is Severity.HIGH

    def test_worst_severity_is_none_on_a_clean_scan(self, context: ServerContext) -> None:
        clean = ScanReport(context=context, results=[], started_at="now", duration_ms=1.0)
        assert clean.worst_severity is None

    def test_to_dict_carries_server_summary_and_checks(self, report: ScanReport) -> None:
        data = report.to_dict()
        assert data["server"]["database"] == "appdb"
        assert data["summary"]["high"] == 1
        assert len(data["checks"]) == 2
        assert data["checks"][1]["status"] == "skipped"
        assert data["checks"][1]["skip_reason"] == "missing extension: pgstattuple"

    def test_category_is_serialised_as_text(self, report: ScanReport) -> None:
        assert report.to_dict()["checks"][0]["category"] == "performance"
        assert str(Category.INDEXES) == "indexes"
