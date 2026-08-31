"""Renderers.

Checks produce data; these modules decide how it looks. To add an output format
you add a module here and leave every check alone.
"""

from pgscope.report.html import render_html
from pgscope.report.json_out import render_json
from pgscope.report.terminal import render_terminal

__all__ = ["render_html", "render_json", "render_terminal"]
