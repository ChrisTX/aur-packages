"""Colours for what is asked and warned about on a terminal: the 16 of its own theme, never needed to
understand the text, and left out where it goes elsewhere or NO_COLOR is set."""

import os
import shutil
import sys
import textwrap
from collections.abc import Sequence
from typing import Self, TextIO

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


class Styled(str):
    """A cell of a table in a style of its own, rather than its column's."""

    code: str

    def __new__(cls, text: str, code: str) -> Self:
        styled = super().__new__(cls, text)
        styled.code = code
        return styled


def table(header: Sequence[str], groups: Sequence[Sequence[Sequence[str]]], codes: Sequence[str] = ()) -> str:
    """A table with grid lines: groups of rows with a line between them, their columns in the styles
    of codes. Where it's wider than the terminal, the widest column is wrapped."""
    rows = [header, *(row for group in groups for row in group)]
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    room = shutil.get_terminal_size().columns - 3 * len(widths) - 1
    if (over := sum(widths) - room) > 0:
        widest = widths.index(max(widths))
        widths[widest] = max(widths[widest] - over, 12)

    def border(left: str, middle: str, right: str) -> str:
        return paint(left + middle.join("─" * (width + 2) for width in widths) + right, DIM)

    def lines(row: Sequence[str], columns: Sequence[str]) -> list[str]:
        styles = [
            cell.code if isinstance(cell, Styled) else code for cell, code in zip(row, columns, strict=True)
        ]
        cells = [textwrap.wrap(cell, width) or [""] for cell, width in zip(row, widths, strict=True)]
        found = []
        for number in range(max(map(len, cells))):
            texts = [cell[number] if number < len(cell) else "" for cell in cells]
            padded = [f"{text:<{width}}" for text, width in zip(texts, widths, strict=True)]
            styled = [paint(text, code) if code else text for text, code in zip(padded, styles, strict=True)]
            wall = paint("│", DIM)
            found.append(f"{wall} {f' {wall} '.join(styled)} {wall}")
        return found

    plain = [*codes, *[""] * (len(widths) - len(codes))]
    found = [border("┌", "┬", "┐"), *lines(header, [BOLD] * len(widths))]
    for group in groups:
        found.append(border("├", "┼", "┤"))
        for row in group:
            found += lines(row, plain)
    return "\n".join([*found, border("└", "┴", "┘")])
