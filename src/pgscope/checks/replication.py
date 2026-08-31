"""Replication checks: slots that retain WAL and standbys that fall behind."""

from __future__ import annotations

from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_bytes

_SLOTS_SQL = """
SELECT slot_name                                        AS slot_name,
       slot_type                                        AS slot_type,
       COALESCE(database, '(physical)')                 AS database,
       active                                           AS active,
       wal_status                                       AS wal_status,
       pg_wal_lsn_diff(
           CASE WHEN pg_is_in_recovery()
                THEN pg_last_wal_receive_lsn()
                ELSE pg_current_wal_lsn() END,
           restart_lsn)                                 AS retained_bytes
  FROM pg_replication_slots
 ORDER BY 6 DESC NULLS LAST
"""

_STANDBY_SQL = """
SELECT application_name                                     AS standby,
       client_addr::text                                    AS client_addr,
       state                                                AS state,
       sync_state                                           AS sync_state,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)    AS replay_lag_bytes,
       EXTRACT(epoch FROM replay_lag)                       AS replay_lag_seconds
  FROM pg_stat_replication
 ORDER BY 5 DESC NULLS LAST
"""


@register
class InactiveReplicationSlots(Check):
    """Catch replication slots that keep WAL without a consumer."""

    meta = CheckMeta(
        id="replication_slots",
        title="Replication slot health",
        category=Category.REPLICATION,
        description="Inactive or lost slots, and how much WAL each one pins.",
        rationale=(
            "An inactive slot retains WAL forever. This is the classic way a database "
            "server fills its disk: a decommissioned replica or a stopped logical consumer "
            "leaves its slot behind, and nothing reclaims the segments."
        ),
        min_server_version=130000,
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _SLOTS_SQL)
        if not rows:
            return []

        findings: list[Finding] = []
        problems = [
            r
            for r in rows
            if not r["active"]
            or r["wal_status"] in {"lost", "unreserved"}
            or int(r["retained_bytes"] or 0) >= thresholds.replication_lag_bytes_warn
        ]
        if problems:
            worst = max(int(r["retained_bytes"] or 0) for r in problems)
            lost = [r for r in problems if r["wal_status"] == "lost"]
            if lost:
                severity = Severity.CRITICAL
            elif worst >= thresholds.replication_lag_bytes_warn * 4:
                severity = Severity.HIGH
            else:
                severity = Severity.MEDIUM
            findings.append(
                self.finding(
                    severity,
                    f"{len(problems)} replication slot(s) need attention",
                    (
                        f"Up to {human_bytes(worst)} of WAL is being retained. "
                        "A slot marked 'lost' has already dropped segments its consumer needs."
                    ),
                    remediation=(
                        "Restart the consumer if the slot is still needed, otherwise remove it "
                        "with SELECT pg_drop_replication_slot('slot_name'). Consider setting "
                        "max_slot_wal_keep_size so a stalled slot cannot fill the disk."
                    ),
                    evidence=[
                        {
                            "slot": r["slot_name"],
                            "type": r["slot_type"],
                            "database": r["database"],
                            "active": bool(r["active"]),
                            "wal_status": r["wal_status"],
                            "wal_retained": human_bytes(r["retained_bytes"]),
                        }
                        for r in problems
                    ],
                )
            )

        findings.extend(self._standby_lag(conn, thresholds))
        return findings

    def _standby_lag(
        self, conn: psycopg.Connection[Any], thresholds: Thresholds
    ) -> list[Finding]:
        rows = query(conn, _STANDBY_SQL)
        lagging = [
            r
            for r in rows
            if int(r["replay_lag_bytes"] or 0) >= thresholds.replication_lag_bytes_warn
        ]
        if not lagging:
            return []

        worst = max(int(r["replay_lag_bytes"] or 0) for r in lagging)
        return [
            self.finding(
                Severity.HIGH,
                f"{len(lagging)} standby(s) lagging behind the primary",
                f"The furthest behind is {human_bytes(worst)} of unreplayed WAL.",
                remediation=(
                    "Check the standby for IO saturation or replay conflicts. A synchronous "
                    "standby in this state will also stall commits on the primary."
                ),
                evidence=[
                    {
                        "standby": r["standby"],
                        "client": r["client_addr"],
                        "state": r["state"],
                        "sync_state": r["sync_state"],
                        "replay_lag": human_bytes(r["replay_lag_bytes"]),
                        "replay_lag_seconds": round(float(r["replay_lag_seconds"] or 0), 1),
                    }
                    for r in lagging
                ],
            )
        ]
