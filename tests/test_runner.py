"""Runner behaviour: isolation of failures, skipping, ordering."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from pgscope.config import DEFAULT_THRESHOLDS, Thresholds
from pgscope.models import Category, CheckMeta, CheckStatus, Finding, ServerContext, Severity
from pgscope.registry import Check
from pgscope.runner import run_check, run_scan


def _meta(check_id: str, **kwargs: Any) -> CheckMeta:
    return CheckMeta(
        id=check_id,
        title=check_id,
        category=Category.PERFORMANCE,
        description="d",
        rationale="r",
        **kwargs,
    )


class _Findings(Check):
    meta = _meta("findings_check")

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        return [
            self.finding(Severity.LOW, "low", "d"),
            self.finding(Severity.CRITICAL, "critical", "d"),
            self.finding(Severity.MEDIUM, "medium", "d"),
        ]


class _Clean(Check):
    meta = _meta("clean_check")

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        return []


class _Exploding(Check):
    meta = _meta("exploding_check")

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        raise RuntimeError("column does not exist\nLINE 1: ...")


class _Unprivileged(Check):
    meta = _meta("unprivileged_check")

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        raise psycopg.errors.InsufficientPrivilege("permission denied for view pg_stat_activity")


class _TimingOut(Check):
    meta = _meta("timeout_check")

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")


class _TooNew(Check):
    meta = _meta("too_new_check", min_server_version=990000)

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        raise AssertionError("must never run")


class TestRunCheck:
    def test_findings_are_sorted_worst_first(self, context: ServerContext) -> None:
        result = run_check(_Findings(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.FINDINGS
        assert [f.severity for f in result.findings] == [
            Severity.CRITICAL,
            Severity.MEDIUM,
            Severity.LOW,
        ]

    def test_a_clean_check_reports_ok(self, context: ServerContext) -> None:
        result = run_check(_Clean(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.OK
        assert result.findings == []

    def test_an_exception_becomes_an_error_result(self, context: ServerContext) -> None:
        result = run_check(_Exploding(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.ERROR
        assert result.error is not None
        assert result.error.startswith("RuntimeError:")
        assert "\n" not in result.error  # collapsed for table output

    def test_missing_privileges_is_a_skip_not_an_error(self, context: ServerContext) -> None:
        result = run_check(_Unprivileged(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.SKIPPED
        assert result.skip_reason is not None
        assert "insufficient privileges" in result.skip_reason

    def test_statement_timeout_is_a_skip_with_advice(self, context: ServerContext) -> None:
        result = run_check(_TimingOut(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.SKIPPED
        assert result.skip_reason is not None
        assert "--timeout" in result.skip_reason

    def test_preconditions_are_evaluated_before_running(self, context: ServerContext) -> None:
        result = run_check(_TooNew(), None, context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert result.status is CheckStatus.SKIPPED
        assert result.duration_ms == 0.0


class TestRunScan:
    def test_one_broken_check_does_not_stop_the_others(self, context: ServerContext) -> None:
        report = run_scan(
            None,  # type: ignore[arg-type]
            [_Exploding(), _Findings(), _Clean()],
            context,
            DEFAULT_THRESHOLDS,
        )
        statuses = [r.status for r in report.results]
        assert statuses == [CheckStatus.ERROR, CheckStatus.FINDINGS, CheckStatus.OK]
        assert report.worst_severity is Severity.CRITICAL

    def test_results_keep_the_requested_order(self, context: ServerContext) -> None:
        report = run_scan(
            None,  # type: ignore[arg-type]
            [_Clean(), _Findings()],
            context,
            DEFAULT_THRESHOLDS,
        )
        assert [r.meta.id for r in report.results] == ["clean_check", "findings_check"]

    def test_progress_hook_sees_every_result(self, context: ServerContext) -> None:
        seen: list[str] = []
        run_scan(
            None,  # type: ignore[arg-type]
            [_Clean(), _Exploding()],
            context,
            DEFAULT_THRESHOLDS,
            on_result=lambda check, result: seen.append(f"{check.meta.id}:{result.status}"),
        )
        assert seen == ["clean_check:ok", "exploding_check:error"]

    def test_report_carries_host_and_timing(self, context: ServerContext) -> None:
        report = run_scan(
            None,  # type: ignore[arg-type]
            [_Clean()],
            context,
            DEFAULT_THRESHOLDS,
            host="db.internal:5432",
        )
        assert report.host == "db.internal:5432"
        assert report.duration_ms >= 0
        assert report.started_at.endswith("+00:00")

    def test_thresholds_default_to_the_shared_instance(self, context: ServerContext) -> None:
        report = run_scan(None, [_Clean()], context)  # type: ignore[arg-type]
        assert report.results[0].status is CheckStatus.OK


@pytest.mark.parametrize("severity", list(Severity))
def test_every_severity_survives_a_round_trip(
    context: ServerContext, severity: Severity
) -> None:
    class _One(Check):
        meta = _meta(f"one_{severity.name.lower()}")

        def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
            return [self.finding(severity, "t", "d")]

    report = run_scan(None, [_One()], context, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
    assert report.to_dict()["summary"][severity.name.lower()] == 1
