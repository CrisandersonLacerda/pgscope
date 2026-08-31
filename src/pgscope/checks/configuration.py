"""Configuration audit.

This check reads no tables. It works from the settings already collected into
:class:`~pgscope.models.ServerContext`. Each rule is a single tuple, which keeps
adding one cheap and keeps the reasoning visible in the report.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.db import query
from pgscope.models import Category, CheckMeta, Finding, ServerContext, Severity
from pgscope.registry import Check, register
from pgscope.util import human_bytes


@dataclass(frozen=True, slots=True)
class Rule:
    """One configuration expectation and what to do when it is not met."""

    setting: str
    severity: Severity
    triggers: Callable[[str, ServerContext], bool]
    message: str
    remediation: str


def _is(value: str) -> Callable[[str, ServerContext], bool]:
    return lambda current, _ctx: current == value


def _default_shared_buffers(current: str, ctx: ServerContext) -> bool:
    # shared_buffers is reported in 8 kB blocks; 16384 blocks is the 128 MB default.
    return int(current) * ctx.setting_int("block_size", 8192) <= 128 * 1024 * 1024


_RULES: tuple[Rule, ...] = (
    Rule(
        "fsync",
        Severity.CRITICAL,
        _is("off"),
        "fsync is off: a crash or power loss will corrupt the database beyond recovery.",
        "Set fsync = on. It is only ever acceptable on throwaway instances.",
    ),
    Rule(
        "full_page_writes",
        Severity.HIGH,
        _is("off"),
        "full_page_writes is off: partial page writes after a crash can corrupt data.",
        "Set full_page_writes = on unless the storage guarantees atomic 8 kB writes.",
    ),
    Rule(
        "autovacuum",
        Severity.CRITICAL,
        _is("off"),
        "autovacuum is off: bloat and transaction id wraparound are only a matter of time.",
        "Set autovacuum = on and tune per-table thresholds instead of disabling it.",
    ),
    Rule(
        "track_counts",
        Severity.HIGH,
        _is("off"),
        "track_counts is off, which also disables autovacuum's ability to see work to do.",
        "Set track_counts = on.",
    ),
    Rule(
        "data_checksums",
        Severity.LOW,
        _is("off"),
        "Data checksums are disabled, so silent storage corruption goes undetected.",
        "Enable checksums with pg_checksums on a stopped cluster, or at initdb time.",
    ),
    Rule(
        "wal_level",
        Severity.MEDIUM,
        _is("minimal"),
        "wal_level is minimal: point-in-time recovery and replication are not possible.",
        "Use wal_level = replica (or logical) so base backups and PITR are available.",
    ),
    Rule(
        "shared_buffers",
        Severity.MEDIUM,
        _default_shared_buffers,
        "shared_buffers is at or below the 128 MB default, which usually means nobody "
        "has sized it for this machine yet.",
        "A common starting point is 25% of system RAM, then measure the cache hit ratio.",
    ),
    Rule(
        "log_min_duration_statement",
        Severity.LOW,
        _is("-1"),
        "No statement duration logging: slow queries leave no trace after the fact.",
        "Set log_min_duration_statement to a value such as 1000 (ms) to capture outliers.",
    ),
    Rule(
        "synchronous_commit",
        Severity.MEDIUM,
        _is("off"),
        "synchronous_commit is off: committed transactions can be lost on a crash.",
        "Keep it off only where losing the last few hundred ms of commits is acceptable.",
    ),
)

_NON_DEFAULT_SQL = """
SELECT name, setting, unit, source, short_desc
  FROM pg_settings
 WHERE source NOT IN ('default', 'override')
   AND name NOT IN ('application_name', 'statement_timeout',
                    'default_transaction_read_only', 'transaction_read_only')
 ORDER BY name
 LIMIT 60
"""


@register
class ConfigurationAudit(Check):
    """Flag settings that are unsafe or left at a packaging default."""

    meta = CheckMeta(
        id="config_audit",
        title="Configuration audit",
        category=Category.CONFIGURATION,
        description="Checks durability, visibility and sizing settings against known-good values.",
        rationale=(
            "The configuration problems that cause real incidents are usually dull ones. "
            "Durability switched off for a load test and never switched back on, or a "
            "server still running whatever the distribution package shipped."
        ),
    )

    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        findings: list[Finding] = []
        for rule in _RULES:
            current = ctx.settings.get(rule.setting)
            if current is None:
                continue
            try:
                if not rule.triggers(current, ctx):
                    continue
            except (TypeError, ValueError):  # pragma: no cover - defensive
                continue
            findings.append(
                self.finding(
                    rule.severity,
                    f"{rule.setting} = {self._display(rule.setting, current, ctx)}",
                    rule.message,
                    remediation=rule.remediation,
                    evidence=[
                        {
                            "setting": rule.setting,
                            "value": self._display(rule.setting, current, ctx),
                            "raw": current,
                        }
                    ],
                )
            )

        findings.append(self._non_default_summary(conn))
        return findings

    def _non_default_summary(self, conn: psycopg.Connection[Any]) -> Finding:
        rows = query(conn, _NON_DEFAULT_SQL)
        evidence = [
            {
                "setting": r["name"],
                "value": f"{r['setting']}{' ' + r['unit'] if r['unit'] else ''}",
                "source": r["source"],
            }
            for r in rows
        ]
        return self.finding(
            Severity.INFO,
            f"{len(evidence)} setting(s) differ from the built-in defaults",
            "Listed for the record, so a report can be diffed against another server.",
            evidence=evidence,
        )

    @staticmethod
    def _display(setting: str, value: str, ctx: ServerContext) -> str:
        if setting == "shared_buffers":
            return human_bytes(int(value) * ctx.setting_int("block_size", 8192))
        return value
