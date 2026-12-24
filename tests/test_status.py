"""pkgkiln status, and how the tray shows it."""

import shutil
import subprocess
from pathlib import Path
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
    # What there is, then what does it
    names = labels(found)
    assert names[:2] == ["41 system updates", "1 package to build before the upgrade"]
    assert "1 package held at an old version by the PKGBUILD" in names[2:-2]
    assert names[-2:] == ["Build and upgrade", "Prepare the rebuilds"]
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
    monkeypatch.setattr(tray_icon, "replaced_kernel", lambda: "")
    icon.update()
    assert (icon.title, icon.status) == ("pkgkiln: Everything up to date", "Passive")
    # A replaced kernel shows it again
    monkeypatch.setattr(tray_icon, "replaced_kernel", lambda: "7.3.10-zen1-1-zen")
    icon.update()
    assert (icon.title, icon.status) == (f"pkgkiln: {tray_icon.RESTART}", "Active")


def test_the_menu_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tray_icon, "system_repository", lambda name: False)
    monkeypatch.setattr(tray_icon, "replaced_kernel", lambda: "")
    icon = tray_icon.Tray()

    def menu() -> list[str]:
        icon.update()
        return ["-" if item.separator else item.label.split(":")[0] for item in icon.root.children]

    checks = ["System checked", "Upstream versions checked", "Check now", "Quit"]
    icon.state = {"checked": "2026-12-23T08:01:00+00:00", "updates": []}
    icon.repo = {
        "repository": "ours",
        "checked": "2026-12-23T09:06:44+00:00",
        "updates": [{"name": "cppcheck", "old": "1-1", "new": "2-1"}],
        "reinstall": ["devtools"],
    }
    system = ["1 system update", "1 package to reinstall", "Build and upgrade", "-"]
    # Nothing twice, and no command for outdated packages without any
    assert menu() == [*system, *checks]
    icon.state["updates"] = [{"package": "tool", "pkgbase": "tool", "current": "1", "new": "2"}]
    assert menu() == [
        "1 package outdated",
        "tool  1 → 2",
        "Upgrade the PKGBUILDs",
        "-",
        *system,
        *checks,
    ]
    # Only something to reinstall, which the upgrade does as well
    icon.state["updates"], icon.repo["updates"] = [], []
    assert menu() == [*system[1:], *checks]
    icon.repo["reinstall"] = []
    assert menu() == ["Everything up to date", "-", *checks]


def test_failures_and_new_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tray_icon, "system_repository", lambda name: True)
    icon = tray_icon.Tray()
    icon.repo = {"repository": "ours", "commits": {"tool-git": "abc"}}
    # New commits alone don't show the icon, but are in the menu
    assert tray_icon.repository_lines(icon.repo, {}) == []
    assert labels(icon.repository_items()) == ["1 package with new commits"]
    icon.prepared = {"failed": True, "failures": {"bad": {"times": 2, "again": "2026-12-03T00:00:00+00:00"}}}
    assert tray_icon.repository_lines({}, icon.prepared) == ["1 package failed to build"]
    failed = next(i for i in icon.repository_items() if i.label == "1 package failed to build")
    assert failed.children[0].label.startswith("bad: failed 2 times, tried again after ")
    assert failed.children[-1].label == "Copy journalctl -e -t pkgkiln"
    # Without a package of its own, e.g. as the chroot couldn't be updated
    assert tray_icon.repository_lines({}, {"failed": True}) == ["The preparation failed"]
    text = status.lines({**STATUS, "prepared": icon.prepared, "commits": {"tool-git": "abc"}})
    assert "New commits (pkgkiln sync): tool-git" in text
    assert any(line.startswith("  bad: failed 2 times") for line in text)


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
    assert "cd '/a b' && true;" in command[-1]
    for ran, end in (("true", "Finished."), ("true && false", "Stopped, see above.")):
        script = tray_icon.in_terminal([], "/", ran)[-1]
        shown = subprocess.run(["sh", "-c", script], input="\n", capture_output=True, text=True, check=True)
        assert shown.stdout == f"\n\x1b[1m─── {end} Press Enter to close this window ───\x1b[0m\n"


def test_commands_run_in_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    copied: list[str] = []
    said: list[str] = []
    monkeypatch.setattr(tray_icon, "terminal", lambda: ["kitty"])
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_options: ran.append(command))
    monkeypatch.setattr(tray_icon, "copy_to_clipboard", lambda text: copied.append(text))
    icon = tray_icon.Tray()
    monkeypatch.setattr(icon, "say", lambda title, body: said.append(title))
    update = {"package": "tool", "pkgbase": "tool", "current": "1", "new": "2"}
    icon.state = {"checkout": "/a b", "updates": [update, update]}
    run, copy = icon.upgrade_packages_item(icon.state["updates"]).children
    assert run.command and copy.command
    run.command()
    assert "cd '/a b' && ./pkgkiln-dev upgrade tool;" in ran[0][-1] and not copied
    # What can publish to the AUR is shown and asked about first
    note = {"folder": "tool", "message": "push it", "command": "./pkgkiln-dev push tool"}
    push = icon.maintainers_item(note).children[0].command
    assert push
    push()
    assert "read -r _ && ./pkgkiln-dev push tool;" in ran[1][-1]
    copy.command()
    assert copied.pop() == "cd '/a b' && ./pkgkiln-dev upgrade tool"
    # Without a terminal, the command is copied
    monkeypatch.setattr(tray_icon, "terminal", lambda: None)
    run.command()
    assert (copied, said) == (["cd '/a b' && ./pkgkiln-dev upgrade tool"], ["No terminal found"]) and len(
        ran
    ) == 2


def test_the_terminal_asks_first(tmp_path: Path) -> None:
    script = tray_icon.in_terminal([], str(tmp_path), "touch 'it ran'", confirm=True)[-1]
    # Nobody there to press Enter: not run
    result = subprocess.run(
        ["sh", "-c", script], check=False, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )
    assert "touch 'it ran'" in result.stdout and not (tmp_path / "it ran").exists()
    subprocess.run(["sh", "-c", script], check=True, input="\n\n", capture_output=True, text=True)
    assert (tmp_path / "it ran").exists()
