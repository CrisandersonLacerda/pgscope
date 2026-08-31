"""Integration tests against a real PostgreSQL server.

Opt in by setting ``PGSCOPE_TEST_DSN``. These tests assert on the shape of every
check's SQL rather than on findings: the point is that each statement is valid
on the server under test and returns the columns the check reads.

    export PGSCOPE_TEST_DSN="postgresql://postgres@localhost:5432/postgres"
    pytest -m integration
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from pgscope.config import DEFAULT_THRESHOLDS
from pgscope.db import collect_context, connect, query
from pgscope.models import CheckStatus, ServerContext
from pgscope.registry import Check, all_checks
from pgscope.report import render_html, render_json
from pgscope.runner import run_check, run_scan

pytestmark = pytest.mark.integration

DSN = os.environ.get("PGSCOPE_TEST_DSN", "")

if not DSN:  # pragma: no cover - collection-time guard
    pytest.skip("PGSCOPE_TEST_DSN is not set", allow_module_level=True)


@pytest.fixture(scope="module")
def conn() -> Iterator[psycopg.Connection[Any]]:
    with connect(DSN) as connection:
        yield connection


@pytest.fixture(scope="module")
def ctx(conn: psycopg.Connection[Any]) -> ServerContext:
    return collect_context(conn)


class TestConnection:
    def test_context_describes_the_server(self, ctx: ServerContext) -> None:
        assert ctx.database
        assert ctx.server_version_num >= 120000
        assert "plpgsql" in ctx.extensions
        assert ctx.setting_int("block_size") > 0

    def test_the_session_is_read_only(self, conn: psycopg.Connection[Any]) -> None:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            query(conn, "CREATE TEMP TABLE pgscope_should_not_exist (id int)")

    def test_the_statement_timeout_is_set(self, conn: psycopg.Connection[Any]) -> None:
        assert query(conn, "SHOW statement_timeout")[0]["statement_timeout"] != "0"

    def test_the_application_name_is_stamped(self, conn: psycopg.Connection[Any]) -> None:
        assert query(conn, "SHOW application_name")[0]["application_name"] == "pgscope"

    def test_connect_timeout_is_injected(self) -> None:
        from pgscope.db import _with_connect_timeout

        assert "connect_timeout=7" in _with_connect_timeout("postgresql://h/db", 7)
        assert "connect_timeout=1" in _with_connect_timeout(
            "postgresql://h/db?connect_timeout=1", 9
        )


@pytest.mark.parametrize("check", all_checks(), ids=lambda c: c.meta.id)
def test_every_check_runs_or_skips_cleanly(
    check: Check, conn: psycopg.Connection[Any], ctx: ServerContext
) -> None:
    """No check may raise: it either produces results or reports why it cannot."""
    result = run_check(check, conn, ctx, DEFAULT_THRESHOLDS)
    assert result.status is not CheckStatus.ERROR, result.error


class TestFullScan:
    def test_a_scan_renders_in_every_format(
        self, conn: psycopg.Connection[Any], ctx: ServerContext
    ) -> None:
        report = run_scan(conn, all_checks(), ctx, DEFAULT_THRESHOLDS)
        assert len(report.results) == len(all_checks())

        import json

        data = json.loads(render_json(report))
        assert data["server"]["database"] == ctx.database

        html = render_html(report)
        assert html.startswith("<!doctype html>")
        assert ctx.database in html

    def test_findings_reference_registered_checks(
        self, conn: psycopg.Connection[Any], ctx: ServerContext
    ) -> None:
        report = run_scan(conn, all_checks(), ctx, DEFAULT_THRESHOLDS)
        known = {c.meta.id for c in all_checks()}
        assert all(f.check_id in known for f in report.findings)

    def test_evidence_rows_are_json_serialisable(
        self, conn: psycopg.Connection[Any], ctx: ServerContext
    ) -> None:
        import json

        report = run_scan(conn, all_checks(), ctx, DEFAULT_THRESHOLDS)
        for finding in report.findings:
            json.dumps(finding.to_dict(), default=str)
