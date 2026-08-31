"""Shared fixtures.

The unit suite never touches a database: checks are exercised through fakes so
that model, registry, runner and renderer behaviour can be tested in isolation.
"""

from __future__ import annotations

from typing import Any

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


@pytest.fixture
def context() -> ServerContext:
    return ServerContext(
        database="appdb",
        server_version_num=160004,
        server_version="PostgreSQL 16.4",
        extensions=frozenset({"plpgsql", "pg_stat_statements"}),
        settings={
            "autovacuum": "on",
            "block_size": "8192",
            "shared_buffers": "16384",
            "data_checksums": "on",
            "fsync": "on",
            "max_connections": "100",
        },
        is_superuser=False,
        has_monitor_role=True,
    )


@pytest.fixture
def finding() -> Finding:
    return Finding(
        check_id="demo_check",
        severity=Severity.HIGH,
        title="Something is wrong",
        detail="A longer explanation of what was observed.",
        remediation="Run this to fix it.",
        evidence=(
            {"table": "public.orders", "size": "185 MB", "scans": 0, "active": True},
            {"table": "public.customers", "size": "2 MB", "scans": 12, "active": False},
        ),
    )


@pytest.fixture
def meta() -> CheckMeta:
    return CheckMeta(
        id="demo_check",
        title="Demo check",
        category=Category.PERFORMANCE,
        description="Used by the test suite.",
        rationale="Because tests need a check.",
    )


@pytest.fixture
def report(context: ServerContext, meta: CheckMeta, finding: Finding) -> ScanReport:
    return ScanReport(
        context=context,
        results=[
            CheckResult(meta=meta, status=CheckStatus.FINDINGS, findings=[finding], duration_ms=12),
            CheckResult(
                meta=CheckMeta(
                    id="skipped_check",
                    title="Skipped check",
                    category=Category.MAINTENANCE,
                    description="Never runs here.",
                    rationale="It needs something absent.",
                    requires_extensions=("pgstattuple",),
                ),
                status=CheckStatus.SKIPPED,
                skip_reason="missing extension: pgstattuple",
            ),
        ],
        started_at="2026-01-01T00:00:00+00:00",
        duration_ms=42.5,
        host="localhost:5432",
    )


class FakeCursor:
    """Minimal cursor stand-in that replays canned rows."""

    def __init__(self, rows: list[dict[str, Any]], error: Exception | None = None) -> None:
        self._rows = rows
        self._error = error
        self.description = [("col",)] if rows else None
        self.executed: list[tuple[str, Any]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        if self._error is not None:
            raise self._error
        self.executed.append((sql, params))

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class FakeConnection:
    """Connection stand-in returning the same rows for every query."""

    def __init__(self, rows: list[dict[str, Any]] | None = None, error: Exception | None = None):
        self.rows = rows or []
        self.error = error

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.rows, self.error)


@pytest.fixture
def fake_conn() -> type[FakeConnection]:
    return FakeConnection
