"""Small formatting helpers shared by checks and renderers."""

from __future__ import annotations

_UNITS = ("B", "kB", "MB", "GB", "TB", "PB")


def human_bytes(value: float | int | None) -> str:
    """Format a byte count the way PostgreSQL tooling does (1 kB = 1024 B)."""
    if value is None:
        return "-"
    size = float(value)
    negative = size < 0
    size = abs(size)
    for unit in _UNITS:
        if size < 1024 or unit == _UNITS[-1]:
            text = f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            return f"-{text}" if negative else text
        size /= 1024
    raise AssertionError("unreachable")


def human_seconds(value: float | int | None) -> str:
    """Format a duration in seconds as a compact human string."""
    if value is None:
        return "-"
    seconds = int(value)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h{minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d{hours:02d}h"


def human_ms(value: float | None) -> str:
    """Format milliseconds, switching to seconds once the number gets long."""
    if value is None:
        return "-"
    if value < 1000:
        return f"{value:.1f} ms"
    return human_seconds(value / 1000)


def percent(value: float | None, digits: int = 1) -> str:
    """Format a 0-1 ratio as a percentage."""
    if value is None:
        return "-"
    return f"{value * 100:.{digits}f}%"


def shorten_sql(sql: str | None, limit: int = 160) -> str:
    """Collapse whitespace in a statement and truncate it for display."""
    if not sql:
        return ""
    collapsed = " ".join(sql.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def qualified(schema: str | None, name: str) -> str:
    """Return ``schema.name``, dropping a redundant ``public`` prefix."""
    if not schema or schema == "public":
        return name
    return f"{schema}.{name}"
