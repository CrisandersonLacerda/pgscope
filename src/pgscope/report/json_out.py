"""Machine-readable output, for pipelines and diffing two scans."""

from __future__ import annotations

import json
from typing import Any

from pgscope.models import ScanReport


def render_json(report: ScanReport, *, indent: int | None = 2) -> str:
    """Serialise a report to JSON with a stable key order."""
    return json.dumps(report.to_dict(), indent=indent, default=_fallback, sort_keys=False)


def _fallback(value: Any) -> str:
    """Last resort for types psycopg returns that JSON does not know (dates, Decimal)."""
    return str(value)
