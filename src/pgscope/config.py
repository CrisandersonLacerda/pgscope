"""Tunable thresholds.

Every number a check compares against lives here instead of being buried in a
SQL string. Defaults are conservative values that hold up on OLTP databases;
they can be overridden per site with a TOML file passed to ``--config``.
"""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class Thresholds:
    """Numeric limits that decide whether an observation becomes a finding."""

    # --- performance -------------------------------------------------------
    top_queries_limit: int = 10
    """How many statements to report from pg_stat_statements."""

    slow_query_mean_ms: float = 100.0
    """Mean execution time above which a statement is worth reporting."""

    cache_hit_ratio_warn: float = 0.95
    """Buffer cache hit ratio below this is flagged (0-1)."""

    seq_scan_min_rows: int = 50_000
    """Ignore sequential scans on tables smaller than this (rows)."""

    seq_scan_ratio_warn: float = 0.5
    """Fraction of scans that are sequential before a table is flagged."""

    # --- indexes -----------------------------------------------------------
    unused_index_min_bytes: int = 10 * 1024 * 1024
    """Ignore unused indexes smaller than this."""

    unused_index_min_scans: int = 0
    """An index is considered unused at or below this scan count."""

    fk_index_min_rows: int = 1_000
    """Ignore unindexed foreign keys on tiny child tables."""

    # --- maintenance -------------------------------------------------------
    dead_tuple_ratio_warn: float = 0.20
    """Dead/live tuple ratio that suggests vacuum is falling behind."""

    dead_tuple_min_rows: int = 10_000
    """Ignore dead tuples on tables below this size."""

    stale_analyze_days: int = 14
    """Statistics older than this are considered stale."""

    wraparound_ratio_warn: float = 0.50
    """Fraction of autovacuum_freeze_max_age consumed before warning."""

    bloat_ratio_warn: float = 0.30
    """Free-space ratio above which a table is considered bloated."""

    bloat_min_bytes: int = 100 * 1024 * 1024
    """Only measure bloat on tables at least this large."""

    # --- activity ----------------------------------------------------------
    long_query_seconds: int = 300
    """Active statements running longer than this are reported."""

    idle_in_transaction_seconds: int = 300
    """Sessions idle inside a transaction for longer than this are reported."""

    connection_usage_warn: float = 0.80
    """Used/max connection ratio that triggers a warning."""

    # --- replication -------------------------------------------------------
    replication_lag_bytes_warn: int = 512 * 1024 * 1024
    """WAL retained by an inactive slot before it is flagged."""

    def merge(self, overrides: dict[str, Any]) -> Thresholds:
        """Return a copy with ``overrides`` applied, validating names and types."""
        known = {f.name: str(f.type) for f in fields(self)}
        data = asdict(self)
        for key, value in overrides.items():
            if key not in known:
                raise ValueError(f"unknown threshold {key!r}")
            expected = known[key]
            if isinstance(value, bool):
                raise ValueError(f"threshold {key!r} expects a number, got bool")
            if expected == "int" and not isinstance(value, int):
                raise ValueError(f"threshold {key!r} expects int, got {type(value).__name__}")
            if expected == "float" and not isinstance(value, int | float):
                raise ValueError(f"threshold {key!r} expects float, got {type(value).__name__}")
            data[key] = float(value) if expected == "float" else value
        return Thresholds(**data)

    @classmethod
    def from_toml(cls, path: str | Path) -> Thresholds:
        """Load thresholds from the ``[thresholds]`` table of a TOML file."""
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        section = raw.get("thresholds", {})
        if not isinstance(section, dict):
            raise ValueError("[thresholds] must be a table")
        return cls().merge(section)


DEFAULT_THRESHOLDS = Thresholds()
