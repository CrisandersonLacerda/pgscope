"""Connection handling and server introspection.

pgscope is strictly read-only, and the code enforces it instead of just assuming
it: the session is opened read-only, every query runs under a statement timeout,
and no check issues anything other than a ``SELECT``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from pgscope.models import ServerContext

_SETTINGS_OF_INTEREST = (
    "autovacuum",
    "autovacuum_freeze_max_age",
    "autovacuum_vacuum_scale_factor",
    "block_size",
    "checkpoint_timeout",
    "data_checksums",
    "effective_cache_size",
    "fsync",
    "full_page_writes",
    "log_min_duration_statement",
    "maintenance_work_mem",
    "max_connections",
    "max_wal_size",
    "random_page_cost",
    "shared_buffers",
    "statement_timeout",
    "synchronous_commit",
    "track_counts",
    "wal_level",
    "work_mem",
)

_CONTEXT_SQL = """
SELECT current_database()                                       AS database,
       current_setting('server_version_num')::int               AS version_num,
       version()                                                AS version,
       pg_has_role(current_user, 'pg_monitor', 'USAGE')         AS has_monitor,
       COALESCE((SELECT usesuper FROM pg_user
                  WHERE usename = current_user), false)         AS is_superuser
"""


def _with_connect_timeout(dsn: str, seconds: int) -> str:
    """Add a connect_timeout to the DSN unless the caller already set one.

    Without it, a wrong host or a closed port leaves the CLI hanging on the OS
    default, which on some platforms is minutes.
    """
    params = conninfo_to_dict(dsn)
    params.setdefault("connect_timeout", str(seconds))
    return make_conninfo("", **params)


@contextmanager
def connect(
    dsn: str,
    *,
    statement_timeout_ms: int = 15_000,
    connect_timeout_s: int = 10,
) -> Iterator[psycopg.Connection[Any]]:
    """Open a read-only connection with a bounded statement timeout.

    The connection is autocommit so that ``pg_stat_activity`` snapshots are not
    frozen behind our own transaction, and read-only so that a buggy check can
    never modify the database it is inspecting.
    """
    conn: psycopg.Connection[Any] = psycopg.connect(
        _with_connect_timeout(dsn, connect_timeout_s), autocommit=True, row_factory=dict_row
    )
    try:
        with conn.cursor() as cur:
            # SET does not accept parameters, so the timeout goes through set_config,
            # which does. No string interpolation into SQL anywhere in this codebase.
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cur.execute(
                "SELECT set_config('statement_timeout', %s, false),"
                "       set_config('application_name', 'pgscope', false)",
                (str(int(statement_timeout_ms)),),
            )
        yield conn
    finally:
        conn.close()


def query(
    conn: psycopg.Connection[Any],
    sql: str,
    params: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    """Run a SELECT and return its rows as dictionaries."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        if cur.description is None:
            return []
        return [dict(row) for row in cur.fetchall()]


def collect_context(conn: psycopg.Connection[Any]) -> ServerContext:
    """Gather the server facts every check needs, in one round of queries."""
    base = query(conn, _CONTEXT_SQL)[0]
    extensions = {row["extname"] for row in query(conn, "SELECT extname FROM pg_extension")}

    placeholders = ", ".join(["%s"] * len(_SETTINGS_OF_INTEREST))
    settings = {
        row["name"]: row["setting"]
        for row in query(
            conn,
            f"SELECT name, setting FROM pg_settings WHERE name IN ({placeholders})",
            _SETTINGS_OF_INTEREST,
        )
    }

    return ServerContext(
        database=str(base["database"]),
        server_version_num=int(base["version_num"]),
        server_version=str(base["version"]).split(" on ")[0],
        extensions=frozenset(extensions),
        settings=settings,
        is_superuser=bool(base["is_superuser"]),
        has_monitor_role=bool(base["has_monitor"]),
    )
