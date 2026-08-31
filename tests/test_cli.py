"""CLI contract: options, exit codes and output routing.

The scan command is exercised with the connection layer patched out, so the
whole command path is covered without a database.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pgscope import cli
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

runner = CliRunner()


@pytest.fixture
def fake_scan(monkeypatch: pytest.MonkeyPatch, context: ServerContext) -> dict[str, Any]:
    """Patch connect/collect_context/run_scan so the CLI runs without a server."""
    state: dict[str, Any] = {"severity": Severity.HIGH, "checks": []}

    @contextmanager
    def fake_connect(dsn: str, **kwargs: Any) -> Iterator[object]:
        state["dsn"] = dsn
        state.update(kwargs)
        yield object()

    def fake_run_scan(conn: Any, checks: Any, ctx: Any, *args: Any, **kwargs: Any) -> ScanReport:
        state["checks"] = [c.meta.id for c in checks]
        meta = CheckMeta(
            id="demo_check",
            title="Demo",
            category=Category.INDEXES,
            description="d",
            rationale="r",
        )
        finding = Finding("demo_check", state["severity"], "A finding", "detail")
        return ScanReport(
            context=ctx,
            results=[CheckResult(meta=meta, status=CheckStatus.FINDINGS, findings=[finding])],
            started_at="2026-01-01T00:00:00+00:00",
            duration_ms=1.0,
            host="localhost:5432",
        )

    monkeypatch.setattr(cli, "connect", fake_connect)
    monkeypatch.setattr(cli, "collect_context", lambda conn: context)
    monkeypatch.setattr(cli, "run_scan", fake_run_scan)
    monkeypatch.setattr(cli, "_host_of", lambda conn: "localhost:5432")
    return state


class TestBasicCommands:
    def test_version(self) -> None:
        result = runner.invoke(cli.app, ["version"])
        assert result.exit_code == 0
        assert "pgscope" in result.stdout

    def test_checks_lists_the_catalogue(self) -> None:
        result = runner.invoke(cli.app, ["checks"])
        assert result.exit_code == 0
        assert "fk_without_index" in result.stdout
        assert "pg_stat_statements" in result.stdout

    def test_no_arguments_shows_help(self) -> None:
        result = runner.invoke(cli.app, [])
        assert "scan" in result.stdout


class TestScanOptions:
    def test_missing_dsn_exits_with_a_usage_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("PGSCOPE_DSN", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        result = runner.invoke(cli.app, ["scan"])
        assert result.exit_code == cli.EXIT_ERROR

    def test_dsn_can_come_from_the_environment(
        self, fake_scan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PGSCOPE_DSN", "postgresql://from-env/db")
        result = runner.invoke(cli.app, ["scan", "--fail-on", "never"])
        assert result.exit_code == cli.EXIT_OK
        assert fake_scan["dsn"] == "postgresql://from-env/db"

    def test_unknown_check_id_is_rejected_before_connecting(self) -> None:
        result = runner.invoke(cli.app, ["scan", "-d", "x", "--only", "nope"])
        assert result.exit_code == cli.EXIT_ERROR
        assert "unknown check" in result.output

    def test_unknown_category_is_rejected(self) -> None:
        result = runner.invoke(cli.app, ["scan", "-d", "x", "-c", "storage"])
        assert result.exit_code == cli.EXIT_ERROR
        assert "unknown category" in result.output

    def test_invalid_config_is_rejected(self, tmp_path: Path) -> None:
        config = tmp_path / "c.toml"
        config.write_text("[thresholds]\nbogus = 1\n", encoding="utf-8")
        result = runner.invoke(cli.app, ["scan", "-d", "x", "--config", str(config)])
        assert result.exit_code == cli.EXIT_ERROR
        assert "unknown threshold" in result.output

    def test_only_narrows_the_selection(self, fake_scan: dict[str, Any]) -> None:
        runner.invoke(
            cli.app, ["scan", "-d", "x", "--only", "cache_hit_ratio", "--fail-on", "never"]
        )
        assert fake_scan["checks"] == ["cache_hit_ratio"]

    def test_expensive_checks_are_excluded_by_default(self, fake_scan: dict[str, Any]) -> None:
        runner.invoke(cli.app, ["scan", "-d", "x", "--fail-on", "never"])
        assert "table_bloat" not in fake_scan["checks"]

    def test_include_expensive_adds_them(self, fake_scan: dict[str, Any]) -> None:
        runner.invoke(cli.app, ["scan", "-d", "x", "--include-expensive", "--fail-on", "never"])
        assert "table_bloat" in fake_scan["checks"]

    def test_timeouts_are_passed_to_the_connection(self, fake_scan: dict[str, Any]) -> None:
        runner.invoke(
            cli.app,
            ["scan", "-d", "x", "--timeout", "5000", "--connect-timeout", "3", "--fail-on",
             "never"],
        )
        assert fake_scan["statement_timeout_ms"] == 5000
        assert fake_scan["connect_timeout_s"] == 3


class TestExitCodes:
    def test_findings_at_the_threshold_exit_one(self, fake_scan: dict[str, Any]) -> None:
        fake_scan["severity"] = Severity.HIGH
        result = runner.invoke(cli.app, ["scan", "-d", "x", "--fail-on", "high"])
        assert result.exit_code == cli.EXIT_FINDINGS

    def test_findings_below_the_threshold_exit_zero(self, fake_scan: dict[str, Any]) -> None:
        fake_scan["severity"] = Severity.MEDIUM
        result = runner.invoke(cli.app, ["scan", "-d", "x", "--fail-on", "high"])
        assert result.exit_code == cli.EXIT_OK

    def test_fail_on_never_always_exits_zero(self, fake_scan: dict[str, Any]) -> None:
        fake_scan["severity"] = Severity.CRITICAL
        result = runner.invoke(cli.app, ["scan", "-d", "x", "--fail-on", "never"])
        assert result.exit_code == cli.EXIT_OK


class TestOutput:
    def test_json_to_stdout_is_parseable(self, fake_scan: dict[str, Any]) -> None:
        result = runner.invoke(
            cli.app, ["scan", "-d", "x", "-f", "json", "--fail-on", "never", "-q"]
        )
        assert result.exit_code == cli.EXIT_OK
        assert json.loads(result.stdout)["server"]["database"] == "appdb"

    def test_html_is_written_to_a_file(
        self, fake_scan: dict[str, Any], tmp_path: Path
    ) -> None:
        target = tmp_path / "report.html"
        result = runner.invoke(
            cli.app,
            ["scan", "-d", "x", "-f", "html", "-o", str(target), "--fail-on", "never", "-q"],
        )
        assert result.exit_code == cli.EXIT_OK
        assert target.read_text(encoding="utf-8").startswith("<!doctype html>")

    def test_terminal_output_can_be_saved_as_text(
        self, fake_scan: dict[str, Any], tmp_path: Path
    ) -> None:
        target = tmp_path / "report.txt"
        runner.invoke(
            cli.app, ["scan", "-d", "x", "-o", str(target), "--fail-on", "never", "-q"]
        )
        assert "A finding" in target.read_text(encoding="utf-8")

    def test_min_severity_filters_the_terminal_report(
        self, fake_scan: dict[str, Any]
    ) -> None:
        fake_scan["severity"] = Severity.LOW
        result = runner.invoke(
            cli.app,
            ["scan", "-d", "x", "--min-severity", "high", "--fail-on", "never", "-q"],
        )
        assert "A finding" not in result.stdout
