"""Checks about where time is actually going: statements, cache and scans."""

from __future__ import annotations

from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_bytes, human_ms, percent, qualified, shorten_sql

_TOP_QUERIES_SQL = """
SELECT s.queryid::text                                        AS queryid,
       s.calls                                                AS calls,
       s.total_exec_time                                      AS total_ms,
       s.mean_exec_time                                       AS mean_ms,
       s.rows                                                 AS rows,
       s.shared_blks_hit                                      AS blks_hit,
       s.shared_blks_read                                     AS blks_read,
       s.query                                                AS query
  FROM pg_stat_statements s
  JOIN pg_database d ON d.oid = s.dbid
 WHERE d.datname = current_database()
   AND s.calls > 0
   AND s.query !~* '^\\s*(begin|commit|rollback|set|show|deallocate|discard|reset)\\M'
 ORDER BY s.total_exec_time DESC
 LIMIT %s
"""

_CACHE_SQL = """
SELECT COALESCE(sum(blks_hit), 0)  AS hits,
       COALESCE(sum(blks_read), 0) AS reads,
       max(stats_reset)            AS stats_reset
  FROM pg_stat_database
 WHERE datname = current_database()
"""

_SEQ_SCAN_SQL = """
SELECT schemaname                          AS schema,
       relname                             AS table_name,
       seq_scan                            AS seq_scan,
       seq_tup_read                        AS seq_tup_read,
       COALESCE(idx_scan, 0)               AS idx_scan,
       n_live_tup                          AS live_rows,
       pg_total_relation_size(relid)       AS bytes
  FROM pg_stat_user_tables
 WHERE seq_scan > 0
   AND n_live_tup >= %s
 ORDER BY seq_tup_read DESC
 LIMIT 50
"""


@register
class TopQueries(Check):
    """Surface the statements consuming the most server time."""

    meta = CheckMeta(
        id="top_queries",
        title="Most expensive statements",
        category=Category.PERFORMANCE,
        description="Ranks normalised statements by accumulated execution time.",
        rationale=(
            "Total time, not per-call time, is what saturates a server. A 5 ms query "
            "called a million times costs more than a 3 s report run twice a day."
        ),
        requires_extensions=("pg_stat_statements",),
        min_server_version=130000,
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _TOP_QUERIES_SQL, (thresholds.top_queries_limit,))
        if not rows:
            return []

        grand_total = sum(float(r["total_ms"] or 0) for r in rows)
        evidence: list[dict[str, Any]] = []
        worst_mean = 0.0
        for row in rows:
            total_ms = float(row["total_ms"] or 0)
            mean_ms = float(row["mean_ms"] or 0)
            worst_mean = max(worst_mean, mean_ms)
            hit = int(row["blks_hit"] or 0)
            read = int(row["blks_read"] or 0)
            evidence.append(
                {
                    "queryid": row["queryid"],
                    "calls": int(row["calls"]),
                    "total_time": human_ms(total_ms),
                    "mean_time": human_ms(mean_ms),
                    "rows_per_call": round(int(row["rows"]) / max(int(row["calls"]), 1), 1),
                    "cache_hit": percent(hit / (hit + read)) if hit + read else "-",
                    "share_of_top": percent(total_ms / grand_total) if grand_total else "-",
                    "query": shorten_sql(row["query"]),
                }
            )

        severity = Severity.MEDIUM if worst_mean >= thresholds.slow_query_mean_ms else Severity.INFO
        return [
            self.finding(
                severity,
                f"Top {len(evidence)} statements by total execution time",
                (
                    f"The slowest statement averages {human_ms(worst_mean)} per call. "
                    "Counters are cumulative since the last pg_stat_statements reset."
                ),
                remediation=(
                    "Run EXPLAIN (ANALYZE, BUFFERS) on the top entries. Reset the baseline "
                    "with SELECT pg_stat_statements_reset() before a measurement window."
                ),
                evidence=evidence,
            )
        ]


@register
class CacheHitRatio(Check):
    """Detect a working set that no longer fits in shared buffers."""

    meta = CheckMeta(
        id="cache_hit_ratio",
        title="Buffer cache hit ratio",
        category=Category.PERFORMANCE,
        description="Compares buffer hits against disk reads for the current database.",
        rationale=(
            "A hit ratio under ~95% on an OLTP database usually means shared_buffers is "
            "too small for the working set, or a large scan is evicting hot pages."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        row = query(conn, _CACHE_SQL)[0]
        hits = int(row["hits"] or 0)
        reads = int(row["reads"] or 0)
        total = hits + reads
        if total == 0:
            return []

        ratio = hits / total
        if ratio >= thresholds.cache_hit_ratio_warn:
            return []

        severity = Severity.HIGH if ratio < 0.90 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"Cache hit ratio is {percent(ratio, 2)}",
                (
                    f"{reads:,} block reads went to disk against {hits:,} buffer hits "
                    f"(target: >= {percent(thresholds.cache_hit_ratio_warn, 0)})."
                ),
                remediation=(
                    "Consider raising shared_buffers (commonly 25% of RAM) and verify that "
                    "reporting queries are not evicting the OLTP working set."
                ),
                evidence=[
                    {
                        "hits": hits,
                        "disk_reads": reads,
                        "ratio": percent(ratio, 2),
                        "shared_buffers": ctx.settings.get("shared_buffers", "?"),
                        "stats_reset": str(row["stats_reset"] or "never"),
                    }
                ],
            )
        ]


@register
class HeavySequentialScans(Check):
    """Find large tables that are read mostly by sequential scan."""

    meta = CheckMeta(
        id="seq_scan_heavy",
        title="Large tables scanned sequentially",
        category=Category.PERFORMANCE,
        description="Flags sizeable tables whose reads are dominated by sequential scans.",
        rationale=(
            "A sequential scan on a big table is fine once, and a problem in a loop. "
            "Tables with a high seq-scan share and many rows read per scan are the usual "
            "place a missing index shows up."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _SEQ_SCAN_SQL, (thresholds.seq_scan_min_rows,))
        evidence: list[dict[str, Any]] = []
        for row in rows:
            seq = int(row["seq_scan"])
            idx = int(row["idx_scan"])
            share = seq / (seq + idx) if seq + idx else 1.0
            if share < thresholds.seq_scan_ratio_warn:
                continue
            rows_per_scan = int(row["seq_tup_read"]) / max(seq, 1)
            evidence.append(
                {
                    "table": qualified(row["schema"], row["table_name"]),
                    "size": human_bytes(row["bytes"]),
                    "live_rows": int(row["live_rows"]),
                    "seq_scans": seq,
                    "index_scans": idx,
                    "seq_share": percent(share),
                    "rows_per_seq_scan": round(rows_per_scan),
                }
            )

        if not evidence:
            return []

        severity = Severity.HIGH if len(evidence) > 3 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(evidence)} large table(s) read mostly by sequential scan",
                (
                    "These tables are above the size threshold and are still being scanned "
                    "end to end for most reads, which is the signature of a missing index "
                    "or a non-sargable predicate."
                ),
                remediation=(
                    "Capture the offending statements (pg_stat_statements or "
                    "log_min_duration_statement), EXPLAIN them, and index the filter columns. "
                    "Confirm predicates are not wrapped in functions that block index use."
                ),
                evidence=evidence,
            )
        ]
