"""Live activity checks: blocking, long statements, abandoned transactions, connections."""

from __future__ import annotations

from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_seconds, percent, shorten_sql

_BLOCKING_SQL = """
SELECT blocked.pid                                              AS blocked_pid,
       blocked.usename                                          AS blocked_user,
       blocked.application_name                                 AS blocked_app,
       EXTRACT(epoch FROM now() - blocked.query_start)           AS blocked_seconds,
       blocked.wait_event_type                                   AS wait_event_type,
       blocked.wait_event                                        AS wait_event,
       blocked.query                                             AS blocked_query,
       blocker.pid                                               AS blocking_pid,
       blocker.usename                                           AS blocking_user,
       blocker.state                                             AS blocking_state,
       blocker.query                                             AS blocking_query
  FROM pg_stat_activity blocked
  CROSS JOIN LATERAL unnest(pg_blocking_pids(blocked.pid)) AS b(pid)
  JOIN pg_stat_activity blocker ON blocker.pid = b.pid
 WHERE blocked.pid <> pg_backend_pid()
 ORDER BY blocked_seconds DESC NULLS LAST
 LIMIT 50
"""

_LONG_QUERIES_SQL = """
SELECT pid                                              AS pid,
       usename                                          AS username,
       application_name                                 AS application,
       state                                            AS state,
       EXTRACT(epoch FROM now() - query_start)          AS seconds,
       wait_event_type                                  AS wait_event_type,
       wait_event                                       AS wait_event,
       query                                            AS query
  FROM pg_stat_activity
 WHERE state = 'active'
   AND backend_type = 'client backend'
   AND pid <> pg_backend_pid()
   AND query_start < now() - make_interval(secs => %s)
 ORDER BY query_start
 LIMIT 50
"""

_IDLE_IN_TX_SQL = """
SELECT pid                                              AS pid,
       usename                                          AS username,
       application_name                                 AS application,
       state                                            AS state,
       EXTRACT(epoch FROM now() - xact_start)           AS transaction_seconds,
       EXTRACT(epoch FROM now() - state_change)         AS idle_seconds,
       query                                            AS last_query
  FROM pg_stat_activity
 WHERE state IN ('idle in transaction', 'idle in transaction (aborted)')
   AND pid <> pg_backend_pid()
   AND state_change < now() - make_interval(secs => %s)
 ORDER BY xact_start
 LIMIT 50
"""

_CONNECTIONS_SQL = """
SELECT count(*)                                                   AS total,
       count(*) FILTER (WHERE state = 'active')                   AS active,
       count(*) FILTER (WHERE state = 'idle')                     AS idle,
       count(*) FILTER (WHERE state IN ('idle in transaction',
                                        'idle in transaction (aborted)'))
                                                                  AS idle_in_transaction,
       current_setting('max_connections')::int                    AS max_connections,
       current_setting('superuser_reserved_connections')::int     AS reserved
  FROM pg_stat_activity
 WHERE backend_type = 'client backend'
"""

_CONNECTIONS_BY_APP_SQL = """
SELECT COALESCE(NULLIF(application_name, ''), '(unset)') AS application,
       COALESCE(usename, '(none)')                       AS username,
       count(*)                                          AS connections
  FROM pg_stat_activity
 WHERE backend_type = 'client backend'
 GROUP BY 1, 2
 ORDER BY count(*) DESC
 LIMIT 10
"""


class _ActivityCheck(Check):
    """Shared precondition: reading other sessions requires a privileged role."""

    def skip_reason(self, ctx: ServerContext) -> str | None:
        base = super().skip_reason(ctx)
        if base is not None:
            return base
        if not ctx.can_read_all_activity:
            return "requires superuser or the pg_monitor role to see other sessions"
        return None


@register
class BlockingLocks(_ActivityCheck):
    """Show sessions currently blocked behind another session's lock."""

    meta = CheckMeta(
        id="blocking_locks",
        title="Blocked sessions",
        category=Category.ACTIVITY,
        description="Sessions waiting on a lock, paired with the session holding it.",
        rationale=(
            "A lock chain is the most common cause of a database that looks 'slow' while "
            "showing almost no CPU use. Naming the blocker turns a vague incident into a "
            "single decision about one process."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _BLOCKING_SQL)
        if not rows:
            return []

        longest = max(float(r["blocked_seconds"] or 0) for r in rows)
        evidence = [
            {
                "blocked_pid": int(r["blocked_pid"]),
                "blocked_for": human_seconds(r["blocked_seconds"]),
                "blocked_user": r["blocked_user"],
                "blocked_app": r["blocked_app"],
                "wait": f"{r['wait_event_type']}:{r['wait_event']}",
                "blocked_query": shorten_sql(r["blocked_query"], 120),
                "blocking_pid": int(r["blocking_pid"]),
                "blocking_state": r["blocking_state"],
                "blocking_query": shorten_sql(r["blocking_query"], 120),
            }
            for r in rows
        ]
        severity = Severity.CRITICAL if longest >= 60 else Severity.HIGH
        return [
            self.finding(
                severity,
                f"{len(rows)} session(s) blocked on locks",
                f"The longest wait has lasted {human_seconds(longest)}.",
                remediation=(
                    "Identify the blocking pid and decide deliberately: let it finish, "
                    "cancel it with pg_cancel_backend(pid), or terminate it with "
                    "pg_terminate_backend(pid). A blocker in 'idle in transaction' is an "
                    "application that forgot to commit."
                ),
                evidence=evidence,
            )
        ]


@register
class LongRunningQueries(_ActivityCheck):
    """Report statements that have been running longer than expected."""

    meta = CheckMeta(
        id="long_running_queries",
        title="Long running statements",
        category=Category.ACTIVITY,
        description="Active client statements older than the configured threshold.",
        rationale=(
            "Besides being slow, a long statement holds its snapshot open, which stops "
            "vacuum from cleaning up any row version newer than it."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _LONG_QUERIES_SQL, (thresholds.long_query_seconds,))
        if not rows:
            return []

        longest = max(float(r["seconds"] or 0) for r in rows)
        evidence = [
            {
                "pid": int(r["pid"]),
                "running_for": human_seconds(r["seconds"]),
                "user": r["username"],
                "application": r["application"],
                "wait": f"{r['wait_event_type']}:{r['wait_event']}"
                if r["wait_event_type"]
                else "running",
                "query": shorten_sql(r["query"], 140),
            }
            for r in rows
        ]
        severity = Severity.HIGH if longest >= thresholds.long_query_seconds * 4 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(rows)} statement(s) running longer than "
                f"{human_seconds(thresholds.long_query_seconds)}",
                f"The oldest has been running for {human_seconds(longest)}.",
                remediation=(
                    "Check the wait column: a lock wait is a blocking problem, an IO wait is "
                    "a plan or hardware problem. Consider a statement_timeout for the roles "
                    "that run application queries."
                ),
                evidence=evidence,
            )
        ]


@register
class IdleInTransaction(_ActivityCheck):
    """Find sessions holding a transaction open while doing nothing."""

    meta = CheckMeta(
        id="idle_in_transaction",
        title="Abandoned transactions",
        category=Category.ACTIVITY,
        description="Sessions idle inside an open transaction beyond the threshold.",
        rationale=(
            "An idle transaction keeps its locks and pins the xmin horizon, so vacuum "
            "cannot reclaim dead rows anywhere in the cluster. One forgotten psql window "
            "can bloat an entire database."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _IDLE_IN_TX_SQL, (thresholds.idle_in_transaction_seconds,))
        if not rows:
            return []

        longest = max(float(r["transaction_seconds"] or 0) for r in rows)
        evidence = [
            {
                "pid": int(r["pid"]),
                "state": r["state"],
                "transaction_open_for": human_seconds(r["transaction_seconds"]),
                "idle_for": human_seconds(r["idle_seconds"]),
                "user": r["username"],
                "application": r["application"],
                "last_query": shorten_sql(r["last_query"], 120),
            }
            for r in rows
        ]
        severity = Severity.HIGH if longest >= 3600 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(rows)} session(s) idle in transaction",
                f"The oldest transaction has been open for {human_seconds(longest)}.",
                remediation=(
                    "Fix the client to commit or roll back promptly, and set "
                    "idle_in_transaction_session_timeout as a safety net."
                ),
                evidence=evidence,
            )
        ]


@register
class ConnectionSaturation(_ActivityCheck):
    """Compare used connections against the configured limit."""

    meta = CheckMeta(
        id="connection_saturation",
        title="Connection slot usage",
        category=Category.ACTIVITY,
        description="Client connections in use versus max_connections.",
        rationale=(
            "Running out of connection slots locks out the application and, often, the DBA "
            "trying to diagnose it. A high idle count usually points at an oversized or "
            "leaking connection pool rather than real concurrency."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        row = query(conn, _CONNECTIONS_SQL)[0]
        total = int(row["total"])
        max_conn = int(row["max_connections"])
        usable = max_conn - int(row["reserved"])
        usage = total / usable if usable else 0.0
        if usage < thresholds.connection_usage_warn:
            return []

        by_app = query(conn, _CONNECTIONS_BY_APP_SQL)
        evidence: list[dict[str, Any]] = [
            {
                "total": total,
                "active": int(row["active"]),
                "idle": int(row["idle"]),
                "idle_in_transaction": int(row["idle_in_transaction"]),
                "usable_slots": usable,
                "usage": percent(usage),
            }
        ]
        evidence.extend(
            {
                "application": r["application"],
                "user": r["username"],
                "connections": int(r["connections"]),
            }
            for r in by_app
        )
        severity = Severity.CRITICAL if usage >= 0.95 else Severity.HIGH
        return [
            self.finding(
                severity,
                f"Connection slots are {percent(usage)} used",
                f"{total} client connections against {usable} usable slots "
                f"(max_connections = {max_conn}).",
                remediation=(
                    "Put a pooler (PgBouncer in transaction mode) in front of the database "
                    "rather than raising max_connections; each backend costs memory. Idle "
                    "connections dominating the count means the pool is oversized."
                ),
                evidence=evidence,
            )
        ]
