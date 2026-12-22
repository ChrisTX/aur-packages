"""Colours only where a terminal shows them."""

import sys

import pytest

from pkgkiln import style


def test_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    plain = "tool (edited): a approve · q quit ? "
    choices = {"a": "approve", "q": "quit"}
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert style.question("tool", choices, "edited") == plain
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert "\x1b[1;36ma\x1b[0m approve" in style.question("tool", choices, "edited")
    monkeypatch.setenv("NO_COLOR", "1")
    assert style.question("tool", choices, "edited") == plain
