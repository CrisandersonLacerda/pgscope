"""Index checks: dead weight, duplicates, broken builds and missing FK support."""

from __future__ import annotations

from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_bytes, qualified

_UNUSED_SQL = """
SELECT s.schemaname                        AS schema,
       s.relname                           AS table_name,
       s.indexrelname                      AS index_name,
       s.idx_scan                          AS idx_scan,
       pg_relation_size(s.indexrelid)      AS bytes,
       pg_get_indexdef(s.indexrelid)       AS definition
  FROM pg_stat_user_indexes s
  JOIN pg_index i ON i.indexrelid = s.indexrelid
 WHERE s.idx_scan <= %s
   AND NOT i.indisunique
   AND NOT i.indisprimary
   AND NOT EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = i.indexrelid)
   AND pg_relation_size(s.indexrelid) >= %s
 ORDER BY pg_relation_size(s.indexrelid) DESC
 LIMIT 50
"""

_STATS_RESET_SQL = """
SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()
"""

_DUPLICATE_SQL = """
SELECT n.nspname                                   AS schema,
       t.relname                                   AS table_name,
       jsonb_agg(jsonb_build_object(
           'index', ic.relname,
           'size',  pg_relation_size(i.indexrelid),
           'unique', i.indisunique,
           'constraint', EXISTS (SELECT 1 FROM pg_constraint c
                                  WHERE c.conindid = i.indexrelid),
           'definition', pg_get_indexdef(i.indexrelid)
       ) ORDER BY i.indisunique DESC, ic.relname)  AS members,
       sum(pg_relation_size(i.indexrelid))         AS bytes
  FROM pg_index i
  JOIN pg_class ic ON ic.oid = i.indexrelid
  JOIN pg_class t  ON t.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
   AND i.indisvalid
 GROUP BY n.nspname, t.relname, i.indkey::text, i.indclass::text, i.indcollation::text,
          COALESCE(pg_get_expr(i.indpred, i.indrelid), ''),
          COALESCE(pg_get_expr(i.indexprs, i.indrelid), '')
HAVING count(*) > 1
 ORDER BY sum(pg_relation_size(i.indexrelid)) DESC
 LIMIT 30
"""

_INVALID_SQL = """
SELECT n.nspname                       AS schema,
       t.relname                       AS table_name,
       ic.relname                      AS index_name,
       i.indisvalid                    AS is_valid,
       i.indisready                    AS is_ready,
       pg_relation_size(i.indexrelid)  AS bytes
  FROM pg_index i
  JOIN pg_class ic ON ic.oid = i.indexrelid
  JOIN pg_class t  ON t.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace
 WHERE (NOT i.indisvalid OR NOT i.indisready)
   AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
 ORDER BY pg_relation_size(i.indexrelid) DESC
"""

_FK_SQL = """
SELECT c.conname                             AS constraint_name,
       n.nspname                             AS schema,
       child.relname                         AS child_table,
       parent.relname                        AS parent_table,
       (SELECT string_agg(a.attname, ', ' ORDER BY x.ord)
          FROM unnest(c.conkey) WITH ORDINALITY AS x(attnum, ord)
          JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = x.attnum)
                                             AS columns,
       COALESCE(st.n_live_tup, 0)            AS live_rows,
       pg_total_relation_size(c.conrelid)    AS bytes
  FROM pg_constraint c
  JOIN pg_class child      ON child.oid = c.conrelid
  JOIN pg_class parent     ON parent.oid = c.confrelid
  JOIN pg_namespace n      ON n.oid = child.relnamespace
  LEFT JOIN pg_stat_user_tables st ON st.relid = c.conrelid
 WHERE c.contype = 'f'
   AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
   AND COALESCE(st.n_live_tup, 0) >= %s
   AND NOT EXISTS (
        SELECT 1
          FROM pg_index i
         WHERE i.indrelid = c.conrelid
           AND i.indisvalid
           AND (string_to_array(i.indkey::text, ' ')::smallint[])[1:array_length(c.conkey, 1)]
               = c.conkey
   )
 ORDER BY COALESCE(st.n_live_tup, 0) DESC
 LIMIT 50
"""


@register
class UnusedIndexes(Check):
    """Report indexes that cost writes and space but serve no reads."""

    meta = CheckMeta(
        id="unused_indexes",
        title="Unused indexes",
        category=Category.INDEXES,
        description="Non-constraint indexes with no recorded scans since the last stats reset.",
        rationale=(
            "Every index is paid for on each INSERT, UPDATE and DELETE, and again during "
            "VACUUM. An index nothing reads is pure overhead. Just remember the counters "
            "are only as old as the last statistics reset, so check the window before "
            "you drop anything."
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
            _UNUSED_SQL,
            (thresholds.unused_index_min_scans, thresholds.unused_index_min_bytes),
        )
        if not rows:
            return []

        reset = query(conn, _STATS_RESET_SQL)[0]["stats_reset"]
        wasted = sum(int(r["bytes"]) for r in rows)
        evidence = [
            {
                "index": qualified(r["schema"], r["index_name"]),
                "table": qualified(r["schema"], r["table_name"]),
                "size": human_bytes(r["bytes"]),
                "scans": int(r["idx_scan"]),
                "definition": r["definition"],
            }
            for r in rows
        ]
        severity = Severity.MEDIUM if wasted >= 100 * 1024 * 1024 else Severity.LOW
        return [
            self.finding(
                severity,
                f"{len(rows)} unused index(es) holding {human_bytes(wasted)}",
                (
                    f"Statistics were last reset at {reset or 'an unknown time'}. "
                    "Indexes supporting a constraint are excluded, as are indexes below "
                    f"{human_bytes(thresholds.unused_index_min_bytes)}."
                ),
                remediation=(
                    "Confirm the counters cover a full business cycle (month-end jobs "
                    "included), then DROP INDEX CONCURRENTLY the survivors."
                ),
                evidence=evidence,
            )
        ]


@register
class DuplicateIndexes(Check):
    """Find index sets that cover exactly the same columns."""

    meta = CheckMeta(
        id="duplicate_indexes",
        title="Duplicate indexes",
        category=Category.INDEXES,
        description="Groups of indexes with identical key columns, operator classes and predicate.",
        rationale=(
            "Duplicates usually appear when a UNIQUE constraint is added on top of an "
            "existing index, or when two migrations create the same index under different "
            "names. The redundant copy doubles write cost for nothing."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _DUPLICATE_SQL)
        if not rows:
            return []

        evidence: list[dict[str, Any]] = []
        wasted = 0
        for row in rows:
            members = list(row["members"])
            sizes = [int(m["size"]) for m in members]
            # Keeping the largest is not the goal; keeping the constrained one is.
            wasted += sum(sorted(sizes)[:-1])
            evidence.append(
                {
                    "table": qualified(row["schema"], row["table_name"]),
                    "indexes": ", ".join(
                        f"{m['index']}{' [unique]' if m['unique'] else ''}"
                        f"{' [constraint]' if m['constraint'] else ''}"
                        for m in members
                    ),
                    "total_size": human_bytes(row["bytes"]),
                    "definition": members[0]["definition"],
                }
            )

        return [
            self.finding(
                Severity.MEDIUM,
                f"{len(rows)} duplicate index group(s), about {human_bytes(wasted)} redundant",
                "Each group below indexes the same columns more than once.",
                remediation=(
                    "Keep the index backing a constraint (marked [constraint] or [unique]) "
                    "and drop the rest with DROP INDEX CONCURRENTLY."
                ),
                evidence=evidence,
            )
        ]


@register
class InvalidIndexes(Check):
    """Detect indexes left broken by a failed build."""

    meta = CheckMeta(
        id="invalid_indexes",
        title="Invalid indexes",
        category=Category.INDEXES,
        description="Indexes marked not valid or not ready in pg_index.",
        rationale=(
            "A failed CREATE INDEX CONCURRENTLY leaves an invalid index behind. The planner "
            "ignores it, but writes still maintain it, which is the worst of both worlds."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _INVALID_SQL)
        if not rows:
            return []

        evidence = [
            {
                "index": qualified(r["schema"], r["index_name"]),
                "table": qualified(r["schema"], r["table_name"]),
                "size": human_bytes(r["bytes"]),
                "valid": bool(r["is_valid"]),
                "ready": bool(r["is_ready"]),
            }
            for r in rows
        ]
        return [
            self.finding(
                Severity.HIGH,
                f"{len(rows)} invalid index(es)",
                (
                    "These indexes are not used by the planner but are still maintained on "
                    "every write, and they block a repeat CREATE INDEX under the same name."
                ),
                remediation=(
                    "Drop each one with DROP INDEX CONCURRENTLY, then rebuild it "
                    "(or use REINDEX INDEX CONCURRENTLY on PostgreSQL 12+)."
                ),
                evidence=evidence,
            )
        ]


@register
class ForeignKeysWithoutIndex(Check):
    """Find foreign keys whose child side has no supporting index."""

    meta = CheckMeta(
        id="fk_without_index",
        title="Foreign keys without an index",
        category=Category.INDEXES,
        description="FK constraints whose columns are not the prefix of any valid index.",
        rationale=(
            "PostgreSQL indexes the parent side automatically but never the child side. "
            "Without it, every DELETE or key UPDATE on the parent scans the whole child "
            "table while holding a lock, and joins on the FK stay sequential."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        rows = query(conn, _FK_SQL, (thresholds.fk_index_min_rows,))
        if not rows:
            return []

        evidence = [
            {
                "constraint": r["constraint_name"],
                "child_table": qualified(r["schema"], r["child_table"]),
                "columns": r["columns"],
                "parent_table": qualified(r["schema"], r["parent_table"]),
                "child_rows": int(r["live_rows"]),
                "child_size": human_bytes(r["bytes"]),
                "suggested": (
                    f"CREATE INDEX CONCURRENTLY ON "
                    f"{qualified(r['schema'], r['child_table'])} ({r['columns']});"
                ),
            }
            for r in rows
        ]
        biggest = max(int(r["live_rows"]) for r in rows)
        severity = Severity.HIGH if biggest >= 1_000_000 else Severity.MEDIUM
        return [
            self.finding(
                severity,
                f"{len(rows)} foreign key(s) without a supporting index",
                (
                    "Child tables below "
                    f"{thresholds.fk_index_min_rows:,} rows are ignored. The largest affected "
                    f"child table holds {biggest:,} rows."
                ),
                remediation=(
                    "Create an index whose leading columns match the FK columns, in the same "
                    "order. The suggested statement is included with each row."
                ),
                evidence=evidence,
            )
        ]
