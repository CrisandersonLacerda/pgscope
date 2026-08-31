"""Check catalogue, selection filters and skip preconditions."""

from __future__ import annotations

from typing import Any

import pytest

from pgscope.config import DEFAULT_THRESHOLDS, Thresholds
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, all_checks, get_check, select_checks


class TestCatalogue:
    def test_every_bundled_check_is_registered(self) -> None:
        ids = {c.meta.id for c in all_checks()}
        assert {
            "top_queries",
            "cache_hit_ratio",
            "seq_scan_heavy",
            "unused_indexes",
            "duplicate_indexes",
            "invalid_indexes",
            "fk_without_index",
            "vacuum_backlog",
            "stale_statistics",
            "xid_wraparound",
            "sequence_exhaustion",
            "table_bloat",
            "blocking_locks",
            "long_running_queries",
            "idle_in_transaction",
            "connection_saturation",
            "config_audit",
            "replication_slots",
        } <= ids

    def test_ids_are_unique(self) -> None:
        ids = [c.meta.id for c in all_checks()]
        assert len(ids) == len(set(ids))

    def test_every_check_documents_itself(self) -> None:
        for check in all_checks():
            assert check.meta.description.strip(), check.meta.id
            assert check.meta.rationale.strip(), check.meta.id
            assert check.meta.category in set(Category)

    def test_unknown_id_raises_with_the_name(self) -> None:
        with pytest.raises(KeyError, match="unknown check: nope"):
            get_check("nope")


class TestSelection:
    def test_default_excludes_expensive_checks(self) -> None:
        ids = {c.meta.id for c in select_checks()}
        assert "table_bloat" not in ids
        assert "cache_hit_ratio" in ids

    def test_expensive_checks_can_be_opted_into(self) -> None:
        ids = {c.meta.id for c in select_checks(include_expensive=True)}
        assert "table_bloat" in ids

    def test_naming_an_expensive_check_explicitly_runs_it(self) -> None:
        selected = select_checks(only=["table_bloat"])
        assert [c.meta.id for c in selected] == ["table_bloat"]

    def test_only_wins_over_category(self) -> None:
        selected = select_checks(only=["cache_hit_ratio"], categories=["indexes"])
        assert [c.meta.id for c in selected] == ["cache_hit_ratio"]

    def test_category_filter(self) -> None:
        selected = select_checks(categories=["indexes"])
        assert selected
        assert all(c.meta.category is Category.INDEXES for c in selected)

    def test_skip_is_applied_last(self) -> None:
        selected = select_checks(categories=["indexes"], skip=["unused_indexes"])
        assert "unused_indexes" not in {c.meta.id for c in selected}

    def test_blank_entries_are_ignored(self) -> None:
        assert select_checks(only=[""]) == select_checks()

    def test_unknown_category_is_reported(self) -> None:
        with pytest.raises(KeyError, match="unknown category"):
            select_checks(categories=["storage"])

    def test_unknown_check_id_is_reported(self) -> None:
        with pytest.raises(KeyError, match="unknown check"):
            select_checks(skip=["typo_here"])


class _VersionedCheck(Check):
    meta = CheckMeta(
        id="_test_versioned",
        title="t",
        category=Category.PERFORMANCE,
        description="d",
        rationale="r",
        requires_extensions=("pg_stat_statements", "pgstattuple"),
        min_server_version=170000,
    )

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        return [self.finding(Severity.LOW, "t", "d")]


class _ExtensionCheck(Check):
    meta = CheckMeta(
        id="_test_extension",
        title="t",
        category=Category.PERFORMANCE,
        description="d",
        rationale="r",
        requires_extensions=("pg_stat_statements", "pgstattuple"),
    )

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        return []


class _PlainCheck(Check):
    meta = CheckMeta(
        id="_test_plain",
        title="t",
        category=Category.PERFORMANCE,
        description="d",
        rationale="r",
    )

    def run(self, conn: Any, ctx: ServerContext, thresholds: Thresholds) -> list[Finding]:
        return []


class TestSkipReason:
    def test_reports_the_required_version(self, context: ServerContext) -> None:
        reason = _VersionedCheck().skip_reason(context)
        assert reason is not None
        assert "PostgreSQL 17+" in reason
        assert "16.4" in reason

    def test_version_is_checked_before_extensions(self, context: ServerContext) -> None:
        reason = _VersionedCheck().skip_reason(context)
        assert reason is not None
        assert "extension" not in reason

    def test_reports_only_the_extensions_that_are_absent(self, context: ServerContext) -> None:
        reason = _ExtensionCheck().skip_reason(context)
        assert reason is not None
        assert "missing extension" in reason
        assert "pgstattuple" in reason
        assert "pg_stat_statements" not in reason  # this one is installed

    def test_returns_none_when_requirements_are_met(self, context: ServerContext) -> None:
        assert _PlainCheck().skip_reason(context) is None

    def test_activity_checks_need_a_privileged_role(self, context: ServerContext) -> None:
        unprivileged = ServerContext(
            database=context.database,
            server_version_num=context.server_version_num,
            server_version=context.server_version,
            extensions=context.extensions,
            settings=context.settings,
            is_superuser=False,
            has_monitor_role=False,
        )
        reason = get_check("blocking_locks").skip_reason(unprivileged)
        assert reason is not None
        assert "pg_monitor" in reason
        assert get_check("blocking_locks").skip_reason(context) is None

    def test_finding_helper_stamps_the_check_id(self, context: ServerContext) -> None:
        finding = _VersionedCheck().finding(Severity.HIGH, "title", "detail")
        assert finding.check_id == "_test_versioned"
        assert finding.evidence == ()


def test_thresholds_default_is_shared_and_unmodified() -> None:
    assert Thresholds() == DEFAULT_THRESHOLDS
