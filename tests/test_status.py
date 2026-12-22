"""pkgkiln status, and how the tray shows it."""

import shutil
from typing import Any

import pytest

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


UPGRADE: dict[str, Any] = {
    **STATUS,
    "registry": "ours",
    "updates": [{"name": f"p{n}", "old": "1-1", "new": "2-1"} for n in range(41)],
    "first": ["e"],
    "stuck": {"h": "dotnet=11.0.1"},
}


def test_an_upgrade_in_the_lines() -> None:
    lines = status.lines(UPGRADE)
    assert "Needs a new PKGBUILD: h is held at dotnet=11.0.1, which nothing has any more" in lines
    assert "41 packages to upgrade (pacman -Syu):" in lines and "  p0 1-1 -> 2-1" in lines
    assert "To build before that upgrade (pkgkiln sync): e" in lines


def labels(items: list[tray_icon.MenuItem]) -> list[str]:
    return [item.label for item in items if item.label]


def test_the_menu_of_an_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tray_icon, "system_repository", lambda name: name == "aur")
    icon = tray_icon.Tray()
    icon.repo = UPGRADE
    found = icon.repository_items()
    assert labels(found)[:5] == [
        "41 system updates",
        "1 package to build before the upgrade",
        "1 package held at an old version by the PKGBUILD",
        "Build and upgrade in a terminal",
        "Prepare the rebuilds",
    ]
    updates = next(item for item in found if item.label == "41 system updates")
    assert len(updates.children) == tray_icon.LISTED + 1 and updates.children[-1].label == "… and 1 more"
    icon.update()
    assert (icon.title, icon.icon, icon.status) == (
        "pkgkiln: 41 system updates",
        tray_icon.ICON_UPDATES,
        "Active",
    )
    # An older status.json, and nothing to do: the icon goes to the overflow
    icon.repo = {"repository": "aur", "reinstall": [], "rebuilds": {}, "aur": []}
    icon.update()
    assert (icon.title, icon.status) == ("pkgkiln: Everything up to date", "Passive")


def test_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    there = {"kitty", "xterm"}
    monkeypatch.setattr(shutil, "which", lambda name: name if name in there else None)
    monkeypatch.delenv("TERMINAL", raising=False)
    assert tray_icon.terminal() == ["kitty"]
    monkeypatch.setenv("TERMINAL", "xterm -fa Mono")
    assert tray_icon.terminal() == ["xterm", "-fa", "Mono", "-e"]
    there.clear()
    assert tray_icon.terminal() is None
    command = tray_icon.in_terminal(["kitty"], "/a b", "true")
    # Outside the icon's own service, which would take pacman with it
    assert command[:3] == ["systemd-run", "--user", "--scope"]
    assert command[-1].startswith("cd '/a b' && true; ")
