"""Scan orchestration.

The runner is deliberately dumb: it decides whether a check may run, times it,
and catches its failures. One broken check must never abort a scan, because
somebody looking at a production incident still needs the other sixteen answers.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import psycopg

from pgscope.config import DEFAULT_THRESHOLDS, Thresholds
from pgscope.models import CheckResult, CheckStatus, ScanReport, ServerContext
from pgscope.registry import Check

ProgressHook = Callable[[Check, CheckResult], None]


def run_check(
    check: Check,
    conn: psycopg.Connection[Any],
    ctx: ServerContext,
    thresholds: Thresholds,
) -> CheckResult:
    """Run one check, converting any failure into a reportable result."""
    skip = check.skip_reason(ctx)
    if skip is not None:
        return CheckResult(meta=check.meta, status=CheckStatus.SKIPPED, skip_reason=skip)

    started = time.perf_counter()
    try:
        findings = check.run(conn, ctx, thresholds)
    except psycopg.errors.InsufficientPrivilege as exc:
        return CheckResult(
            meta=check.meta,
            status=CheckStatus.SKIPPED,
            skip_reason=f"insufficient privileges: {_clean(exc)}",
            duration_ms=(time.perf_counter() - started) * 1000,
        )
    except psycopg.errors.QueryCanceled:
        return CheckResult(
            meta=check.meta,
            status=CheckStatus.SKIPPED,
            skip_reason="statement timeout exceeded (raise --timeout to run this check)",
            duration_ms=(time.perf_counter() - started) * 1000,
        )
    except Exception as exc:
        return CheckResult(
            meta=check.meta,
            status=CheckStatus.ERROR,
            error=f"{type(exc).__name__}: {_clean(exc)}",
            duration_ms=(time.perf_counter() - started) * 1000,
        )

    duration_ms = (time.perf_counter() - started) * 1000
    status = CheckStatus.FINDINGS if findings else CheckStatus.OK
    return CheckResult(
        meta=check.meta,
        status=status,
        findings=sorted(findings, key=lambda f: -f.severity),
        duration_ms=duration_ms,
    )


def run_scan(
    conn: psycopg.Connection[Any],
    checks: Sequence[Check],
    ctx: ServerContext,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    *,
    host: str = "",
    on_result: ProgressHook | None = None,
) -> ScanReport:
    """Run every check in order and assemble the report."""
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    started = time.perf_counter()

    results: list[CheckResult] = []
    for check in checks:
        result = run_check(check, conn, ctx, thresholds)
        results.append(result)
        if on_result is not None:
            on_result(check, result)

    return ScanReport(
        context=ctx,
        results=results,
        started_at=started_at,
        duration_ms=(time.perf_counter() - started) * 1000,
        host=host,
    )


def _clean(exc: Exception) -> str:
    """Collapse a multi-line psycopg error into something table-friendly."""
    return " ".join(str(exc).split())[:300]
