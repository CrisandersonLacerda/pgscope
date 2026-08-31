"""Check verdicts, driven by synthetic rows.

These tests cover judgement rather than SQL. Given a set of rows, does the check
fire, and at the right severity? The SQL itself gets exercised by the integration
suite against real servers.
"""

from __future__ import annotations

from typing import Any

import pytest

from pgscope.checks.activity import (
    BlockingLocks,
    ConnectionSaturation,
    IdleInTransaction,
    LongRunningQueries,
)
from pgscope.checks.configuration import ConfigurationAudit
from pgscope.checks.indexes import (
    DuplicateIndexes,
    ForeignKeysWithoutIndex,
    InvalidIndexes,
    UnusedIndexes,
)
from pgscope.checks.maintenance import (
    SequenceExhaustion,
    StaleStatistics,
    TableBloat,
    TransactionIdWraparound,
    VacuumBacklog,
)
from pgscope.checks.performance import CacheHitRatio, HeavySequentialScans, TopQueries
from pgscope.checks.replication import InactiveReplicationSlots
from pgscope.config import DEFAULT_THRESHOLDS
from pgscope.models import ServerContext, Severity
from pgscope.registry import Check


class ScriptedCursor:
    def __init__(self, owner: ScriptedConnection) -> None:
        self._owner = owner
        self._rows: list[dict[str, Any]] = []
        self.description: list[tuple[str]] | None = None

    def __enter__(self) -> ScriptedCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._rows = self._owner.rows_for(sql)
        self.description = [("col",)]

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class ScriptedConnection:
    """Returns canned rows for the first matching SQL fragment."""

    def __init__(self, responses: dict[str, list[dict[str, Any]]]) -> None:
        self.responses = responses
        self.seen: list[str] = []

    def rows_for(self, sql: str) -> list[dict[str, Any]]:
        self.seen.append(sql)
        for fragment, rows in self.responses.items():
            if fragment in sql:
                return rows
        return []

    def cursor(self) -> ScriptedCursor:
        return ScriptedCursor(self)


def run(check: Check, responses: dict[str, list[dict[str, Any]]], ctx: ServerContext) -> Any:
    return check.run(ScriptedConnection(responses), ctx, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]


class TestCacheHitRatio:
    def test_silent_when_the_ratio_is_healthy(self, context: ServerContext) -> None:
        rows = [{"hits": 990, "reads": 10, "stats_reset": None}]
        assert run(CacheHitRatio(), {"pg_stat_database": rows}, context) == []

    def test_silent_when_there_is_no_traffic_yet(self, context: ServerContext) -> None:
        rows = [{"hits": 0, "reads": 0, "stats_reset": None}]
        assert run(CacheHitRatio(), {"pg_stat_database": rows}, context) == []

    def test_medium_just_below_the_threshold(self, context: ServerContext) -> None:
        rows = [{"hits": 930, "reads": 70, "stats_reset": None}]
        findings = run(CacheHitRatio(), {"pg_stat_database": rows}, context)
        assert findings[0].severity is Severity.MEDIUM

    def test_high_below_ninety_percent(self, context: ServerContext) -> None:
        rows = [{"hits": 800, "reads": 200, "stats_reset": None}]
        findings = run(CacheHitRatio(), {"pg_stat_database": rows}, context)
        assert findings[0].severity is Severity.HIGH
        assert "80.00%" in findings[0].title


class TestHeavySequentialScans:
    @staticmethod
    def _table(seq: int, idx: int) -> dict[str, Any]:
        return {
            "schema": "public",
            "table_name": "orders",
            "seq_scan": seq,
            "seq_tup_read": seq * 1000,
            "idx_scan": idx,
            "live_rows": 500_000,
            "bytes": 200 * 1024 * 1024,
        }

    def test_ignores_tables_read_mostly_by_index(self, context: ServerContext) -> None:
        assert run(HeavySequentialScans(), {"pg_stat_user_tables": [self._table(10, 990)]},
                   context) == []

    def test_fires_when_sequential_scans_dominate(self, context: ServerContext) -> None:
        findings = run(
            HeavySequentialScans(), {"pg_stat_user_tables": [self._table(900, 100)]}, context
        )
        assert findings[0].severity is Severity.MEDIUM
        assert findings[0].evidence[0]["seq_share"] == "90.0%"

    def test_escalates_when_many_tables_are_affected(self, context: ServerContext) -> None:
        rows = [dict(self._table(900, 0), table_name=f"t{i}") for i in range(5)]
        findings = run(HeavySequentialScans(), {"pg_stat_user_tables": rows}, context)
        assert findings[0].severity is Severity.HIGH


class TestUnusedIndexes:
    @staticmethod
    def _index(size: int) -> dict[str, Any]:
        return {
            "schema": "public",
            "table_name": "orders",
            "index_name": "idx_orders_note",
            "idx_scan": 0,
            "bytes": size,
            "definition": "CREATE INDEX idx_orders_note ON orders (note)",
        }

    def test_silent_without_rows(self, context: ServerContext) -> None:
        assert run(UnusedIndexes(), {}, context) == []

    def test_low_for_a_small_amount_of_waste(self, context: ServerContext) -> None:
        findings = run(
            UnusedIndexes(),
            {"pg_stat_user_indexes": [self._index(20 * 1024 * 1024)],
             "stats_reset": [{"stats_reset": None}]},
            context,
        )
        assert findings[0].severity is Severity.LOW
        assert "an unknown time" in findings[0].detail

    def test_medium_once_the_waste_is_substantial(self, context: ServerContext) -> None:
        findings = run(
            UnusedIndexes(),
            {"pg_stat_user_indexes": [self._index(300 * 1024 * 1024)],
             "stats_reset": [{"stats_reset": "2026-01-01"}]},
            context,
        )
        assert findings[0].severity is Severity.MEDIUM
        assert "300.0 MB" in findings[0].title


class TestDuplicateIndexes:
    def test_counts_every_copy_but_the_largest_as_waste(self, context: ServerContext) -> None:
        rows = [
            {
                "schema": "public",
                "table_name": "customers",
                "bytes": 3 * 1024 * 1024,
                "members": [
                    {"index": "customers_pkey", "size": 2 * 1024 * 1024, "unique": True,
                     "constraint": True, "definition": "CREATE UNIQUE INDEX ..."},
                    {"index": "idx_dup", "size": 1024 * 1024, "unique": False,
                     "constraint": False, "definition": "CREATE INDEX ..."},
                ],
            }
        ]
        findings = run(DuplicateIndexes(), {"pg_index": rows}, context)
        assert findings[0].severity is Severity.MEDIUM
        assert "1.0 MB redundant" in findings[0].title

    def test_marks_which_copy_is_protected(self, context: ServerContext) -> None:
        rows = [
            {
                "schema": "public",
                "table_name": "customers",
                "bytes": 1024,
                "members": [
                    {"index": "customers_pkey", "size": 512, "unique": True,
                     "constraint": True, "definition": "d"},
                    {"index": "idx_dup", "size": 512, "unique": False,
                     "constraint": False, "definition": "d"},
                ],
            }
        ]
        indexes = run(DuplicateIndexes(), {"pg_index": rows}, context)[0].evidence[0]["indexes"]
        assert "customers_pkey [unique] [constraint]" in indexes
        assert "idx_dup" in indexes and "idx_dup [" not in indexes


class TestInvalidIndexes:
    def test_always_high(self, context: ServerContext) -> None:
        rows = [
            {
                "schema": "public",
                "table_name": "orders",
                "index_name": "idx_broken",
                "is_valid": False,
                "is_ready": True,
                "bytes": 1024,
            }
        ]
        findings = run(InvalidIndexes(), {"pg_index": rows}, context)
        assert findings[0].severity is Severity.HIGH
        assert "CONCURRENTLY" in (findings[0].remediation or "")


class TestForeignKeysWithoutIndex:
    @staticmethod
    def _fk(rows: int) -> dict[str, Any]:
        return {
            "constraint_name": "orders_customer_id_fkey",
            "schema": "public",
            "child_table": "orders",
            "parent_table": "customers",
            "columns": "customer_id",
            "live_rows": rows,
            "bytes": 1024,
        }

    def test_medium_for_a_moderate_child_table(self, context: ServerContext) -> None:
        findings = run(ForeignKeysWithoutIndex(), {"pg_constraint": [self._fk(50_000)]}, context)
        assert findings[0].severity is Severity.MEDIUM

    def test_high_once_the_child_table_is_large(self, context: ServerContext) -> None:
        findings = run(ForeignKeysWithoutIndex(), {"pg_constraint": [self._fk(2_000_000)]},
                       context)
        assert findings[0].severity is Severity.HIGH

    def test_suggests_a_concrete_statement(self, context: ServerContext) -> None:
        findings = run(ForeignKeysWithoutIndex(), {"pg_constraint": [self._fk(5_000)]}, context)
        assert findings[0].evidence[0]["suggested"] == (
            "CREATE INDEX CONCURRENTLY ON orders (customer_id);"
        )


class TestVacuumBacklog:
    @staticmethod
    def _table(live: int, dead: int) -> dict[str, Any]:
        return {
            "schema": "public",
            "table_name": "orders",
            "live_rows": live,
            "dead_rows": dead,
            "last_vacuum": None,
            "last_autovacuum": None,
            "bytes": 1024,
        }

    def test_disabled_autovacuum_is_critical_and_short_circuits(
        self, context: ServerContext
    ) -> None:
        ctx = ServerContext(
            database=context.database,
            server_version_num=context.server_version_num,
            server_version=context.server_version,
            extensions=context.extensions,
            settings={**context.settings, "autovacuum": "off"},
            is_superuser=context.is_superuser,
            has_monitor_role=context.has_monitor_role,
        )
        conn = ScriptedConnection({})
        findings = VacuumBacklog().run(conn, ctx, DEFAULT_THRESHOLDS)  # type: ignore[arg-type]
        assert findings[0].severity is Severity.CRITICAL
        assert conn.seen == []  # no query needed to know this is wrong

    def test_ignores_a_small_dead_ratio(self, context: ServerContext) -> None:
        rows = [self._table(1_000_000, 50_000)]
        assert run(VacuumBacklog(), {"pg_stat_user_tables": rows}, context) == []

    def test_medium_above_the_threshold(self, context: ServerContext) -> None:
        findings = run(VacuumBacklog(), {"pg_stat_user_tables": [self._table(100, 40)]}, context)
        assert findings[0].severity is Severity.MEDIUM

    def test_high_when_most_rows_are_dead(self, context: ServerContext) -> None:
        findings = run(VacuumBacklog(), {"pg_stat_user_tables": [self._table(100, 100)]}, context)
        assert findings[0].severity is Severity.HIGH
        assert findings[0].evidence[0]["last_autovacuum"] == "never"


class TestStaleStatistics:
    def test_high_when_a_table_was_never_analysed(self, context: ServerContext) -> None:
        rows = [
            {
                "schema": "public",
                "table_name": "orders",
                "live_rows": 500_000,
                "mods_since_analyze": 450_000,
                "last_any_analyze": None,
                "age_days": None,
            }
        ]
        findings = run(StaleStatistics(), {"pg_stat_user_tables": rows}, context)
        assert findings[0].severity is Severity.HIGH
        assert "never been analysed" in findings[0].detail

    def test_medium_when_merely_old(self, context: ServerContext) -> None:
        rows = [
            {
                "schema": "public",
                "table_name": "orders",
                "live_rows": 500_000,
                "mods_since_analyze": 10,
                "last_any_analyze": "2026-01-01",
                "age_days": 40.0,
            }
        ]
        findings = run(StaleStatistics(), {"pg_stat_user_tables": rows}, context)
        assert findings[0].severity is Severity.MEDIUM


class TestTransactionIdWraparound:
    @staticmethod
    def _db(age: int) -> list[dict[str, Any]]:
        return [{"database": "appdb", "xid_age": age, "max_age": 200_000_000}]

    def test_silent_well_below_the_freeze_limit(self, context: ServerContext) -> None:
        assert run(TransactionIdWraparound(), {"pg_database": self._db(10_000_000)}, context) == []

    @pytest.mark.parametrize(
        ("age", "expected"),
        [
            (120_000_000, Severity.MEDIUM),
            (160_000_000, Severity.HIGH),
            (190_000_000, Severity.CRITICAL),
        ],
    )
    def test_escalates_with_age(
        self, context: ServerContext, age: int, expected: Severity
    ) -> None:
        findings = run(TransactionIdWraparound(), {"pg_database": self._db(age)}, context)
        assert findings[0].severity is expected


class TestSequenceExhaustion:
    @staticmethod
    def _sequence(last: int) -> list[dict[str, Any]]:
        return [
            {
                "schema": "public",
                "sequence_name": "orders_id_seq",
                "last_value": last,
                "max_value": 2_147_483_647,
                "increment_by": 1,
                "cycles": False,
            }
        ]

    def test_silent_below_sixty_percent(self, context: ServerContext) -> None:
        assert run(SequenceExhaustion(), {"pg_sequences": self._sequence(1_000_000_000)},
                   context) == []

    @pytest.mark.parametrize(
        ("last", "expected"),
        [
            (1_400_000_000, Severity.MEDIUM),
            (1_700_000_000, Severity.HIGH),
            (2_100_000_000, Severity.CRITICAL),
        ],
    )
    def test_escalates_as_the_ceiling_approaches(
        self, context: ServerContext, last: int, expected: Severity
    ) -> None:
        findings = run(SequenceExhaustion(), {"pg_sequences": self._sequence(last)}, context)
        assert findings[0].severity is expected

    def test_ignores_a_sequence_with_no_ceiling(self, context: ServerContext) -> None:
        rows = self._sequence(10)
        rows[0]["max_value"] = 0
        assert run(SequenceExhaustion(), {"pg_sequences": rows}, context) == []


class TestTableBloat:
    def test_measures_each_candidate_and_filters_by_ratio(self, context: ServerContext) -> None:
        responses = {
            "pg_relation_size(c.oid) >=": [
                {
                    "schema": "public",
                    "table_name": "orders",
                    "qualified_name": "public.orders",
                    "bytes": 500 * 1024 * 1024,
                }
            ],
            "pgstattuple_approx": [
                {
                    "approx_free_percent": 55.0,
                    "dead_tuple_percent": 3.0,
                    "approx_free_space": 275 * 1024 * 1024,
                }
            ],
        }
        findings = run(TableBloat(), responses, context)
        assert findings[0].severity is Severity.HIGH
        assert findings[0].evidence[0]["free_percent"] == "55.0%"

    def test_ignores_tables_below_the_bloat_ratio(self, context: ServerContext) -> None:
        responses = {
            "pg_relation_size(c.oid) >=": [
                {"schema": "public", "table_name": "orders",
                 "qualified_name": "public.orders", "bytes": 500 * 1024 * 1024}
            ],
            "pgstattuple_approx": [
                {"approx_free_percent": 5.0, "dead_tuple_percent": 0.0,
                 "approx_free_space": 1024}
            ],
        }
        assert run(TableBloat(), responses, context) == []


class TestActivity:
    def test_blocking_locks_escalate_with_wait_time(self, context: ServerContext) -> None:
        row = {
            "blocked_pid": 101, "blocked_user": "app", "blocked_app": "api",
            "blocked_seconds": 120.0, "wait_event_type": "Lock", "wait_event": "transactionid",
            "blocked_query": "UPDATE orders SET x = 1", "blocking_pid": 55,
            "blocking_user": "dba", "blocking_state": "idle in transaction",
            "blocking_query": "BEGIN",
        }
        assert run(BlockingLocks(), {"pg_blocking_pids": [row]}, context)[0].severity is (
            Severity.CRITICAL
        )
        row["blocked_seconds"] = 5.0
        assert run(BlockingLocks(), {"pg_blocking_pids": [row]}, context)[0].severity is (
            Severity.HIGH
        )

    def test_long_running_queries_report_the_wait_state(self, context: ServerContext) -> None:
        row = {
            "pid": 7, "username": "app", "application": "cron", "state": "active",
            "seconds": 400.0, "wait_event_type": "IO", "wait_event": "DataFileRead",
            "query": "SELECT 1",
        }
        findings = run(LongRunningQueries(), {"state = 'active'": [row]}, context)
        assert findings[0].severity is Severity.MEDIUM
        assert findings[0].evidence[0]["wait"] == "IO:DataFileRead"

    def test_a_very_long_query_is_high(self, context: ServerContext) -> None:
        row = {
            "pid": 7, "username": "app", "application": "cron", "state": "active",
            "seconds": 5000.0, "wait_event_type": None, "wait_event": None, "query": "SELECT 1",
        }
        findings = run(LongRunningQueries(), {"state = 'active'": [row]}, context)
        assert findings[0].severity is Severity.HIGH
        assert findings[0].evidence[0]["wait"] == "running"

    def test_idle_in_transaction_escalates_after_an_hour(self, context: ServerContext) -> None:
        row = {
            "pid": 9, "username": "app", "application": "psql", "state": "idle in transaction",
            "transaction_seconds": 7200.0, "idle_seconds": 7100.0, "last_query": "SELECT 1",
        }
        findings = run(IdleInTransaction(), {"idle in transaction": [row]}, context)
        assert findings[0].severity is Severity.HIGH

    def test_connection_saturation_uses_usable_slots(self, context: ServerContext) -> None:
        row = {
            "total": 85, "active": 10, "idle": 70, "idle_in_transaction": 5,
            "max_connections": 100, "reserved": 3,
        }
        by_app = [{"application": "api", "username": "app", "connections": 60}]
        findings = run(
            ConnectionSaturation(),
            {"GROUP BY": by_app, "current_setting('max_connections')": [row]},
            context,
        )
        assert findings[0].severity is Severity.HIGH
        assert findings[0].evidence[0]["usable_slots"] == 97
        assert findings[0].evidence[1]["application"] == "api"

    def test_connection_saturation_is_critical_when_nearly_full(
        self, context: ServerContext
    ) -> None:
        row = {
            "total": 96, "active": 90, "idle": 6, "idle_in_transaction": 0,
            "max_connections": 100, "reserved": 3,
        }
        findings = run(
            ConnectionSaturation(),
            {"GROUP BY": [], "current_setting('max_connections')": [row]},
            context,
        )
        assert findings[0].severity is Severity.CRITICAL


class TestConfigurationAudit:
    def _ctx(self, context: ServerContext, **overrides: str) -> ServerContext:
        return ServerContext(
            database=context.database,
            server_version_num=context.server_version_num,
            server_version=context.server_version,
            extensions=context.extensions,
            settings={**context.settings, **overrides},
            is_superuser=context.is_superuser,
            has_monitor_role=context.has_monitor_role,
        )

    def test_fsync_off_is_critical(self, context: ServerContext) -> None:
        findings = run(ConfigurationAudit(), {}, self._ctx(context, fsync="off"))
        assert any(f.severity is Severity.CRITICAL and "fsync" in f.title for f in findings)

    def test_autovacuum_off_is_critical(self, context: ServerContext) -> None:
        findings = run(ConfigurationAudit(), {}, self._ctx(context, autovacuum="off"))
        assert any(f.severity is Severity.CRITICAL and "autovacuum" in f.title for f in findings)

    def test_default_shared_buffers_is_reported_in_bytes(self, context: ServerContext) -> None:
        findings = run(ConfigurationAudit(), {}, self._ctx(context, shared_buffers="16384"))
        assert any(f.title == "shared_buffers = 128.0 MB" for f in findings)

    def test_larger_shared_buffers_pass(self, context: ServerContext) -> None:
        findings = run(ConfigurationAudit(), {}, self._ctx(context, shared_buffers="524288"))
        assert not any("shared_buffers" in f.title for f in findings)

    def test_always_emits_an_informational_settings_inventory(
        self, context: ServerContext
    ) -> None:
        findings = run(ConfigurationAudit(), {}, context)
        assert findings[-1].severity is Severity.INFO
        assert "differ from the built-in defaults" in findings[-1].title

    def test_absent_settings_are_skipped(self, context: ServerContext) -> None:
        bare = ServerContext(
            database="d", server_version_num=160000, server_version="v",
            extensions=frozenset(), settings={}, is_superuser=False, has_monitor_role=False,
        )
        findings = run(ConfigurationAudit(), {}, bare)
        assert len(findings) == 1  # only the inventory


class TestReplicationSlots:
    @staticmethod
    def _slot(**kwargs: Any) -> dict[str, Any]:
        return {
            "slot_name": "replica_1", "slot_type": "physical", "database": "(physical)",
            "active": True, "wal_status": "reserved", "retained_bytes": 1024,
            **kwargs,
        }

    def test_healthy_slots_are_silent(self, context: ServerContext) -> None:
        assert run(InactiveReplicationSlots(), {"pg_replication_slots": [self._slot()]},
                   context) == []

    def test_an_inactive_slot_is_reported(self, context: ServerContext) -> None:
        findings = run(
            InactiveReplicationSlots(),
            {"pg_replication_slots": [self._slot(active=False)]},
            context,
        )
        assert findings[0].severity is Severity.MEDIUM

    def test_a_lost_slot_is_critical(self, context: ServerContext) -> None:
        findings = run(
            InactiveReplicationSlots(),
            {"pg_replication_slots": [self._slot(active=False, wal_status="lost")]},
            context,
        )
        assert findings[0].severity is Severity.CRITICAL

    def test_a_lagging_standby_is_reported_separately(self, context: ServerContext) -> None:
        responses = {
            "pg_replication_slots": [self._slot()],
            "pg_stat_replication": [
                {
                    "standby": "replica_1", "client_addr": "10.0.0.2", "state": "streaming",
                    "sync_state": "async", "replay_lag_bytes": 4 * 1024 * 1024 * 1024,
                    "replay_lag_seconds": 120.0,
                }
            ],
        }
        findings = run(InactiveReplicationSlots(), responses, context)
        assert len(findings) == 1
        assert findings[0].severity is Severity.HIGH
        assert "lagging behind" in findings[0].title


class TestTopQueries:
    @staticmethod
    def _statement(mean: float) -> dict[str, Any]:
        return {
            "queryid": "123", "calls": 1000, "total_ms": mean * 1000, "mean_ms": mean,
            "rows": 1000, "blks_hit": 900, "blks_read": 100,
            "query": "SELECT * FROM orders WHERE id = $1",
        }

    def test_informational_when_everything_is_fast(self, context: ServerContext) -> None:
        findings = run(TopQueries(), {"pg_stat_statements": [self._statement(5.0)]}, context)
        assert findings[0].severity is Severity.INFO

    def test_medium_once_a_statement_is_slow_on_average(self, context: ServerContext) -> None:
        findings = run(TopQueries(), {"pg_stat_statements": [self._statement(250.0)]}, context)
        assert findings[0].severity is Severity.MEDIUM
        assert findings[0].evidence[0]["cache_hit"] == "90.0%"
        assert findings[0].evidence[0]["share_of_top"] == "100.0%"

    def test_silent_with_no_statements_recorded(self, context: ServerContext) -> None:
        assert run(TopQueries(), {}, context) == []
