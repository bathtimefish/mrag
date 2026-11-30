"""The rich consoles the CLI prints through.

Off a terminal (a pipe, CI, an agent's subprocess) rich assumes 80 columns
and breaks long lines with real newlines, so a message holding a long path
reached stderr split in two. Soft wrap leaves line breaking to whatever
displays the text; tables and panels still lay out to the console's width.
"""

from __future__ import annotations

from rich.console import Console


def make_console(*, stderr: bool = False) -> Console:
    """Return a console that never inserts line breaks into printed text."""
    return Console(stderr=stderr, soft_wrap=True)
