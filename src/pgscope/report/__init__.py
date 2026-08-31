"""Renderers.

Checks produce data; these modules decide how it looks. Adding an output format
means adding a module here, not touching a single check.
"""

from pgscope.report.html import render_html
from pgscope.report.json_out import render_json
from pgscope.report.terminal import render_terminal

__all__ = ["render_html", "render_json", "render_terminal"]
