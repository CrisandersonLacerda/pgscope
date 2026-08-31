"""Core data model shared by checks, renderers and the CLI.

Everything the scanner produces is a plain, JSON-serialisable dataclass. Checks
never print, never write to the database and never decide how output looks -
they only return :class:`Finding` objects. That separation is what makes the
terminal, HTML and JSON renderers interchangeable.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any


class Severity(enum.IntEnum):
    """Severity of a finding, ordered so that comparisons work naturally."""

    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4

    @property
    def label(self) -> str:
        return self.name

    @classmethod
    def parse(cls, value: str) -> Severity:
        try:
            return cls[value.strip().upper()]
        except KeyError as exc:  # pragma: no cover - argument validation
            valid = ", ".join(s.name.lower() for s in cls)
            raise ValueError(f"unknown severity {value!r} (expected one of: {valid})") from exc


class Category(enum.StrEnum):
    """Broad grouping used to organise checks in reports."""

    PERFORMANCE = "performance"
    INDEXES = "indexes"
    MAINTENANCE = "maintenance"
    ACTIVITY = "activity"
    CONFIGURATION = "configuration"
    REPLICATION = "replication"


class CheckStatus(enum.StrEnum):
    """Outcome of running a single check."""

    OK = "ok"
    """The check ran and found nothing worth reporting."""

    FINDINGS = "findings"
    """The check ran and produced at least one finding."""

    SKIPPED = "skipped"
    """Preconditions were not met (missing extension, old server, no permission)."""

    ERROR = "error"
    """The check raised an unexpected error; the scan continues regardless."""


@dataclass(frozen=True, slots=True)
class CheckMeta:
    """Static description of a check, used for listing and documentation."""

    id: str
    title: str
    category: Category
    description: str
    rationale: str
    requires_extensions: tuple[str, ...] = ()
    min_server_version: int = 100000
    """Minimum ``server_version_num`` (e.g. ``120000`` for PostgreSQL 12)."""

    expensive: bool = False
    """True when the check performs heavy I/O and must be opted into."""


@dataclass(frozen=True, slots=True)
class Finding:
    """A single actionable observation about the target database."""

    check_id: str
    severity: Severity
    title: str
    detail: str
    remediation: str | None = None
    evidence: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "severity": self.severity.name.lower(),
            "title": self.title,
            "detail": self.detail,
            "remediation": self.remediation,
            "evidence": [dict(row) for row in self.evidence],
        }


@dataclass(slots=True)
class CheckResult:
    """What a check reports back to the runner."""

    meta: CheckMeta
    status: CheckStatus
    findings: list[Finding] = field(default_factory=list)
    skip_reason: str | None = None
    error: str | None = None
    duration_ms: float = 0.0

    @property
    def max_severity(self) -> Severity | None:
        if not self.findings:
            return None
        return max(f.severity for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.meta.id,
            "title": self.meta.title,
            "category": str(self.meta.category),
            "status": str(self.status),
            "skip_reason": self.skip_reason,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True, slots=True)
class ServerContext:
    """Facts about the target server, collected once and shared by all checks."""

    database: str
    server_version_num: int
    server_version: str
    extensions: frozenset[str]
    settings: dict[str, str]
    is_superuser: bool
    has_monitor_role: bool

    def setting_int(self, name: str, default: int = 0) -> int:
        raw = self.settings.get(name)
        if raw is None:
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    @property
    def version_text(self) -> str:
        major, rest = divmod(self.server_version_num, 10000)
        minor = rest % 100
        return f"{major}.{minor}"

    @property
    def can_read_all_activity(self) -> bool:
        """Whether ``pg_stat_activity`` exposes other users' queries."""
        return self.is_superuser or self.has_monitor_role


@dataclass(slots=True)
class ScanReport:
    """Aggregated result of a full scan."""

    context: ServerContext
    results: list[CheckResult]
    started_at: str
    duration_ms: float
    host: str = ""

    @property
    def findings(self) -> list[Finding]:
        return [f for r in self.results for f in r.findings]

    @property
    def worst_severity(self) -> Severity | None:
        findings = self.findings
        return max((f.severity for f in findings), default=None)

    def counts_by_severity(self) -> dict[Severity, int]:
        counts = dict.fromkeys(Severity, 0)
        for finding in self.findings:
            counts[finding.severity] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "pgscope_version": _version(),
            "started_at": self.started_at,
            "duration_ms": round(self.duration_ms, 2),
            "server": {
                "host": self.host,
                "database": self.context.database,
                "version": self.context.server_version,
                "version_num": self.context.server_version_num,
                "extensions": sorted(self.context.extensions),
            },
            "summary": {
                sev.name.lower(): count for sev, count in self.counts_by_severity().items()
            },
            "checks": [r.to_dict() for r in self.results],
        }


def _version() -> str:
    from pgscope import __version__

    return __version__
