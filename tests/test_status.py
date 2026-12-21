"""pkgkiln status, and how the tray shows it."""

from typing import Any

from pkgkiln import status, tray_icon

STATUS: dict[str, Any] = {
    "checked": "2026-12-21T18:00:00+00:00",
    "repository": "aur",
    "checkout": "/checkout",
    "prepared": {"time": "2026-12-21T04:00:00+00:00", "ready": ["a-1-1-any.pkg.tar.zst"], "waiting": ["b"]},
    "reinstall": ["c", "d"],
    "rebuilds": {"e": "built against f 1-1, the repository has 2-1"},
    "aur": [{"folder": "g", "reference": "aur orphaned", "message": "orphaned"}],
}


def test_lines() -> None:
    assert status.lines(STATUS) == [
        "aur, checked 2026-12-21T18:00:00+00:00",
        (
            "Prepared 2026-12-21T04:00:00+00:00: 1 file ready to publish, 1 package waiting for a review "
            "(pkgkiln sync publishes them)"
        ),
        "  waiting: b",
        "To reinstall (pkgkiln reinstall): c d",
        "Rebuild due: e: built against f 1-1, the repository has 2-1",
        "AUR: g: orphaned",
    ]


def test_tray_lines() -> None:
    assert tray_icon.repository_lines(STATUS, STATUS["prepared"]) == [
        "1 package waiting for your review",
        "Prepared packages ready to publish",
        "2 packages to reinstall",
        "1 rebuild due",
    ]
    # Nothing to do: no lines, so the icon stays in the overflow
    assert tray_icon.repository_lines({"repository": "aur"}, {}) == []
