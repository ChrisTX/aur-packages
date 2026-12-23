"""Colours for what is asked and warned about on a terminal: the 16 of its own theme, never needed to
understand the text, and left out where it goes elsewhere or NO_COLOR is set."""

import os
import sys
from typing import TextIO

BOLD = "1"
DIM = "2"
KEY = "1;36"
WARNING = "1;33"
GOOD = "32"


def paint(text: str, code: str, stream: TextIO | None = None) -> str:
    """Text in a style, if the stream it goes to (stdout) is a terminal that has them."""
    plain = os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb"
    return text if plain or not (stream or sys.stdout).isatty() else f"\x1b[{code}m{text}\x1b[0m"


def heading(text: str, stream: TextIO | None = None) -> str:
    """A rule with a title, between the output of one program and the next: a line of its own kind, as
    pacman's steps and ours both start with ::."""
    return f"\n{paint(f'─── {text} ───', BOLD, stream)}\n"


def question(subject: str, choices: dict[str, str], note: str = "") -> str:
    """The prompt of a question answered by a key: what it's about, each key and what it does."""
    asked = paint(subject, BOLD) + (f" {paint(f'({note})', WARNING)}" if note else "")
    keys = paint(" · ", DIM).join(f"{paint(key, KEY)} {what}" for key, what in choices.items())
    return f"{asked}: {keys} ? "
