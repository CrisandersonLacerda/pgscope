"""Maintenance checks: vacuum, statistics, transaction id age, sequences, bloat."""

from __future__ import annotations

from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_bytes, percent, qualified

_DEAD_TUPLES_SQL = """
SELECT schemaname                     AS schema,
       relname                        AS table_name,
       n_live_tup                     AS live_rows,
       n_dead_tup                     AS dead_rows,
       last_vacuum                    AS last_vacuum,
       last_autovacuum                AS last_autovacuum,
       pg_total_relation_size(relid)  AS bytes
  FROM pg_stat_user_tables
 WHERE n_dead_tup >= %s
 ORDER BY n_dead_tup DESC
 LIMIT 50
"""

_STALE_STATS_SQL = """
SELECT schemaname                                     AS schema,
       relname                                        AS table_name,
       n_live_tup                                     AS live_rows,
       n_mod_since_analyze                            AS mods_since_analyze,
       GREATEST(last_analyze, last_autoanalyze)       AS last_any_analyze,
       EXTRACT(epoch FROM now()
               - GREATEST(last_analyze, last_autoanalyze)) / 86400.0 AS age_days
  FROM pg_stat_user_tables
 WHERE n_live_tup >= %s
   AND (GREATEST(last_analyze, last_autoanalyze) IS NULL
        OR GREATEST(last_analyze, last_autoanalyze) < now() - make_interval(days => %s))
 ORDER BY n_live_tup DESC
 LIMIT 50
"""

_WRAPAROUND_DB_SQL = """
SELECT datname                                          AS database,
       age(datfrozenxid)                                AS xid_age,
       current_setting('autovacuum_freeze_max_age')::bigint AS max_age
  FROM pg_database
 WHERE datallowconn
 ORDER BY age(datfrozenxid) DESC
"""

_WRAPAROUND_TABLE_SQL = """
SELECT n.nspname                        AS schema,
       c.relname                        AS table_name,
       age(c.relfrozenxid)              AS xid_age,
       pg_total_relation_size(c.oid)    AS bytes
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind IN ('r', 'm', 't')
   AND n.nspname NOT IN ('pg_catalog', 'information_schema')
 ORDER BY age(c.relfrozenxid) DESC
 LIMIT 10
"""

_SEQUENCES_SQL = """
SELECT schemaname     AS schema,
       sequencename   AS sequence_name,
       last_value     AS last_value,
       max_value      AS max_value,
       increment_by   AS increment_by,
       cycle          AS cycles
  FROM pg_sequences
 WHERE last_value IS NOT NULL
   AND NOT cycle
   AND increment_by > 0
 ORDER BY last_value::numeric / NULLIF(max_value, 0)::numeric DESC
 LIMIT 50
"""

_BLOAT_CANDIDATES_SQL = """
SELECT n.nspname                     AS schema,
       c.relname                     AS table_name,
       c.oid::regclass::text         AS qualified_name,
       pg_relation_size(c.oid)       AS bytes
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind = 'r'
   AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
   AND pg_relation_size(c.oid) >= %s
 ORDER BY pg_relation_size(c.oid) DESC
 LIMIT 25
"""


@register
class VacuumBacklog(Check):
    """Spot tables where dead tuples are piling up faster than vacuum clears them."""

    meta = CheckMeta(
        id="vacuum_backlog",
        title="Dead tuple backlog",
        category=Category.MAINTENANCE,
        description="Tables whose dead/live tuple ratio suggests autovacuum is behind.",
        rationale=(
            "Dead tuples are rows that MVCC still keeps around. They inflate every scan "
            "and every index, and they are the raw material of table bloat. A sustained "
            "high ratio means autovacuum is not keeping up with the write rate."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        if ctx.settings.get("autovacuum") == "off":
            return [
                self.finding(
                    Severity.CRITICAL,
                    "autovacuum is disabled server-wide",
                    "Without autovacuum, dead tuples accumulate until transaction id "
                    "wraparound forces the server into an emergency shutdown.",
                    remediation="Set autovacuum = on and reload the configuration.",
                    evidence=[{"setting": "autovacuum", "value": "off"}],
                )
            ]

        rows = query(conn, _DEAD_TUPLES_SQL, (thresholds.dead_tuple_min_rows,))
        evidence: list[dict[str, Any]] = []
        worst = 0.0
        for row in rows:
            live = int(row["live_rows"])
            dead = int(row["dead_rows"])
            ratio = dead / (live + dead) if live + dead else 0.0
            if ratio < thresholds.dead_tuple_ratio_warn:
                continue
            worst = max(worst, ratio)
            evidence.append(
                {
                    "table": qualified(row["schema"], row["table_name"]),
                    "size": human_bytes(row["bytes"]),
                    "live_rows": live,
                    "dead_rows": dead,
                    "dead_ratio": percent(ratio),
                    "last_autovacuum": str(row["last_autovacuum"] or "never"),
                    "last_manual_vacuum": str(row["last_vacuum"] or "never"),
                }
            )

        if not evidence:
            return []

        severity = Severity.HIGH if worst >= 0.4 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(evidence)} table(s) with a dead tuple ratio above "
                f"{percent(thresholds.dead_tuple_ratio_warn, 0)}",
                f"The worst table is {percent(worst)} dead rows.",
                remediation=(
                    "Run VACUUM (ANALYZE) on the listed tables, then tune per-table settings, "
                    "for example: ALTER TABLE x SET (autovacuum_vacuum_scale_factor = 0.02, "
                    "autovacuum_vacuum_threshold = 1000). Also check for long-lived "
                    "transactions and stale replication slots holding the xmin horizon back."
                ),
                evidence=evidence,
            )
        ]


@register
class StaleStatistics(Check):
    """Find tables the planner is reasoning about with outdated statistics."""

    meta = CheckMeta(
        id="stale_statistics",
        title="Stale planner statistics",
        category=Category.MAINTENANCE,
        description="Sizeable tables not analysed recently, or never analysed at all.",
        rationale=(
            "The planner picks join orders and access paths from these statistics. When "
            "they are stale, a good query plan silently turns into a bad one. It usually "
            "happens after a bulk load, which is exactly when nobody runs ANALYZE."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(
            conn,
            _STALE_STATS_SQL,
            (thresholds.dead_tuple_min_rows, thresholds.stale_analyze_days),
        )
        if not rows:
            return []

        never = [r for r in rows if r["last_any_analyze"] is None]
        evidence = [
            {
                "table": qualified(r["schema"], r["table_name"]),
                "live_rows": int(r["live_rows"]),
                "last_analyze": str(r["last_any_analyze"] or "never"),
                "age_days": round(float(r["age_days"]), 1) if r["age_days"] is not None else None,
                "rows_modified_since": int(r["mods_since_analyze"] or 0),
            }
            for r in rows
        ]
        severity = Severity.HIGH if never else Severity.MEDIUM
        detail = (
            f"{len(rows)} table(s) have statistics older than "
            f"{thresholds.stale_analyze_days} days."
        )
        if never:
            detail += f" {len(never)} of them have never been analysed."
        return [
            self.finding(
                severity,
                "Planner statistics are out of date",
                detail,
                remediation=(
                    "Run ANALYZE on the listed tables (VACUUM ANALYZE if they also carry dead "
                    "tuples) and add an ANALYZE step at the end of bulk load jobs."
                ),
                evidence=evidence,
            )
        ]


@register
class TransactionIdWraparound(Check):
    """Track how close the cluster is to transaction id wraparound."""

    meta = CheckMeta(
        id="xid_wraparound",
        title="Transaction ID wraparound risk",
        category=Category.MAINTENANCE,
        description="Compares frozen transaction id age against autovacuum_freeze_max_age.",
        rationale=(
            "PostgreSQL transaction ids are 32-bit and wrap around. If freezing falls far "
            "enough behind, the server refuses new writes and requires single-user mode to "
            "recover. This is the single most damaging failure mode a neglected database has."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        databases = query(conn, _WRAPAROUND_DB_SQL)
        if not databases:
            return []

        max_age = int(databases[0]["max_age"])
        worst = max(int(r["xid_age"]) for r in databases)
        ratio = worst / max_age if max_age else 0.0
        if ratio < thresholds.wraparound_ratio_warn:
            return []

        if ratio >= 0.9:
            severity = Severity.CRITICAL
        elif ratio >= 0.75:
            severity = Severity.HIGH
        else:
            severity = Severity.MEDIUM

        evidence: list[dict[str, Any]] = [
            {
                "scope": "database",
                "name": r["database"],
                "xid_age": int(r["xid_age"]),
                "of_freeze_max_age": percent(int(r["xid_age"]) / max_age) if max_age else "-",
            }
            for r in databases
        ]
        for row in query(conn, _WRAPAROUND_TABLE_SQL):
            evidence.append(
                {
                    "scope": "table",
                    "name": qualified(row["schema"], row["table_name"]),
                    "xid_age": int(row["xid_age"]),
                    "of_freeze_max_age": percent(int(row["xid_age"]) / max_age)
                    if max_age
                    else "-",
                    "size": human_bytes(row["bytes"]),
                }
            )

        return [
            self.finding(
                severity,
                f"Oldest transaction id age is {percent(ratio)} of autovacuum_freeze_max_age",
                (
                    f"Highest age is {worst:,} transactions against a freeze limit of "
                    f"{max_age:,}. The hard limit is roughly 2.1 billion."
                ),
                remediation=(
                    "Let autovacuum catch up, or run VACUUM (FREEZE) on the oldest tables "
                    "during a quiet window. Look for the usual blockers: idle-in-transaction "
                    "sessions, abandoned prepared transactions and inactive replication slots."
                ),
                evidence=evidence,
            )
        ]


@register
class SequenceExhaustion(Check):
    """Warn before a sequence hits its ceiling."""

    meta = CheckMeta(
        id="sequence_exhaustion",
        title="Sequences nearing their maximum",
        category=Category.MAINTENANCE,
        description="Non-cycling sequences that have consumed most of their range.",
        rationale=(
            "An integer primary key backed by an exhausted sequence stops accepting inserts "
            "with no warning. Widening the column afterwards means rewriting the table under "
            "an exclusive lock, so this is worth catching months in advance."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _SEQUENCES_SQL)
        evidence: list[dict[str, Any]] = []
        worst = 0.0
        for row in rows:
            last = int(row["last_value"])
            ceiling = int(row["max_value"])
            if ceiling <= 0:
                continue
            used = last / ceiling
            if used < 0.60:
                continue
            worst = max(worst, used)
            evidence.append(
                {
                    "sequence": qualified(row["schema"], row["sequence_name"]),
                    "last_value": last,
                    "max_value": ceiling,
                    "consumed": percent(used, 2),
                    "increment": int(row["increment_by"]),
                }
            )

        if not evidence:
            return []

        if worst >= 0.90:
            severity = Severity.CRITICAL
        elif worst >= 0.75:
            severity = Severity.HIGH
        else:
            severity = Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(evidence)} sequence(s) above 60% of their range",
                f"The most consumed sequence is at {percent(worst, 2)} of its maximum value.",
                remediation=(
                    "For a 32-bit key, migrate the column to bigint (add a new column, "
                    "backfill, swap) before the ceiling is reached. Verify no application "
                    "code depends on the value fitting in 32 bits."
                ),
                evidence=evidence,
            )
        ]


@register
class TableBloat(Check):
    """Measure real free space inside large tables."""

    meta = CheckMeta(
        id="table_bloat",
        title="Table bloat",
        category=Category.MAINTENANCE,
        description="Measures free space in the largest tables using pgstattuple_approx.",
        rationale=(
            "Bloat is space a table holds but does not use, left behind by updates and "
            "deletes. This check measures it instead of estimating it from statistics, "
            "which is accurate but reads the table, so it has to be asked for."
        ),
        requires_extensions=("pgstattuple",),
        expensive=True,
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        candidates = query(conn, _BLOAT_CANDIDATES_SQL, (thresholds.bloat_min_bytes,))
        evidence: list[dict[str, Any]] = []
        worst = 0.0
        for row in candidates:
            stats = query(
                conn,
                "SELECT approx_free_percent, dead_tuple_percent, approx_free_space "
                "FROM pgstattuple_approx(%s::regclass)",
                (row["qualified_name"],),
            )
            if not stats:
                continue
            free_ratio = float(stats[0]["approx_free_percent"] or 0) / 100.0
            if free_ratio < thresholds.bloat_ratio_warn:
                continue
            worst = max(worst, free_ratio)
            evidence.append(
                {
                    "table": qualified(row["schema"], row["table_name"]),
                    "size": human_bytes(row["bytes"]),
                    "free_space": human_bytes(stats[0]["approx_free_space"]),
                    "free_percent": percent(free_ratio),
                    "dead_percent": percent(float(stats[0]["dead_tuple_percent"] or 0) / 100.0),
                }
            )

        if not evidence:
            return []

        severity = Severity.HIGH if worst >= 0.5 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(evidence)} large table(s) with significant bloat",
                (
                    f"The worst table is {percent(worst)} free space. Only tables of at least "
                    f"{human_bytes(thresholds.bloat_min_bytes)} were measured."
                ),
                remediation=(
                    "Reclaim space with pg_repack (online) or VACUUM FULL (exclusive lock). "
                    "Then fix the cause: more aggressive autovacuum on the table, or the "
                    "update pattern that produces the churn."
                ),
                evidence=evidence,
            )
        ]
