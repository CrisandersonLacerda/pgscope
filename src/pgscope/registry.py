"""Check base class and registry.

A check is a small, self-contained unit: it declares what it needs (server
version, extensions), runs read-only SQL, and turns rows into findings. Adding
one is a matter of subclassing :class:`Check` and decorating it with
:func:`register`. There is no wiring to update anywhere else.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import Any

import psycopg

from pgscope.config import Thresholds
from pgscope.models import Category, CheckMeta, Finding, ServerContext


class Check(ABC):
    """Base class for every diagnostic check."""

    meta: CheckMeta

    @abstractmethod
    def run(
        self,
        conn: psycopg.Connection[Any],
        ctx: ServerContext,
        thresholds: Thresholds,
    ) -> list[Finding]:
        """Inspect the database and return findings (empty list means healthy)."""

    def skip_reason(self, ctx: ServerContext) -> str | None:
        """Return why this check cannot run here, or ``None`` if it can.

        Subclasses may extend this for requirements that go beyond version and
        extensions, such as needing a privileged role.
        """
        if ctx.server_version_num < self.meta.min_server_version:
            needed = self.meta.min_server_version // 10000
            return f"requires PostgreSQL {needed}+ (server is {ctx.version_text})"
        missing = [ext for ext in self.meta.requires_extensions if ext not in ctx.extensions]
        if missing:
            plural = "s" if len(missing) > 1 else ""
            return f"missing extension{plural}: {', '.join(missing)}"
        return None

    def finding(
        self,
        severity: Any,
        title: str,
        detail: str,
        *,
        remediation: str | None = None,
        evidence: Iterable[dict[str, Any]] = (),
    ) -> Finding:
        """Convenience constructor that stamps the check id automatically."""
        return Finding(
            check_id=self.meta.id,
            severity=severity,
            title=title,
            detail=detail,
            remediation=remediation,
            evidence=tuple(evidence),
        )


_REGISTRY: dict[str, Check] = {}


def register(cls: type[Check]) -> type[Check]:
    """Class decorator that adds a check to the global registry."""
    instance = cls()
    if instance.meta.id in _REGISTRY:
        raise ValueError(f"duplicate check id: {instance.meta.id}")
    _REGISTRY[instance.meta.id] = instance
    return cls


def all_checks() -> list[Check]:
    """Every registered check, ordered by category then id for stable output."""
    _load_builtin_checks()
    return sorted(_REGISTRY.values(), key=lambda c: (str(c.meta.category), c.meta.id))


def get_check(check_id: str) -> Check:
    _load_builtin_checks()
    try:
        return _REGISTRY[check_id]
    except KeyError as exc:
        raise KeyError(f"unknown check: {check_id}") from exc


def select_checks(
    *,
    only: Iterable[str] = (),
    skip: Iterable[str] = (),
    categories: Iterable[str] = (),
    include_expensive: bool = False,
) -> list[Check]:
    """Resolve CLI filters into the list of checks to run.

    ``only`` wins over ``categories``; ``skip`` is applied last. Expensive
    checks stay out unless explicitly requested, either by name or by flag.
    """
    only_set = {c.strip() for c in only if c.strip()}
    skip_set = {c.strip() for c in skip if c.strip()}
    category_set = {c.strip().lower() for c in categories if c.strip()}

    for check_id in only_set | skip_set:
        get_check(check_id)  # raises KeyError with a helpful message
    for name in category_set:
        if name not in {str(c) for c in Category}:
            valid = ", ".join(sorted(str(c) for c in Category))
            raise KeyError(f"unknown category: {name} (valid: {valid})")

    selected = all_checks()
    if only_set:
        selected = [c for c in selected if c.meta.id in only_set]
    elif category_set:
        selected = [c for c in selected if str(c.meta.category) in category_set]
    if not include_expensive and not only_set:
        selected = [c for c in selected if not c.meta.expensive]
    return [c for c in selected if c.meta.id not in skip_set]


def _load_builtin_checks() -> None:
    """Import the bundled check modules so their decorators run (idempotent)."""
    import pgscope.checks  # noqa: F401  (import side effect populates the registry)
