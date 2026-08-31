"""Bundled checks.

Importing this package registers every built-in check. Third-party checks can
be added by importing their module and using :func:`pgscope.registry.register`.
"""

from pgscope.checks import (
    activity,
    configuration,
    indexes,
    maintenance,
    performance,
    replication,
)

__all__ = [
    "activity",
    "configuration",
    "indexes",
    "maintenance",
    "performance",
    "replication",
]
