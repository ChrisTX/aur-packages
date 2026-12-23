"""Reinstalling what a rebuild changed without a new version, and what sync leaves to install."""

from types import SimpleNamespace

import pytest

from pkgkiln import reinstall, sync, unneeded


def entry(name: str, version: str, builddate: int) -> unneeded.Entry:
    return unneeded.parse_desc(f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%BUILDDATE%\n{builddate}\n")


def test_rebuilt() -> None:
    repo = {
        e.name: e
        for e in [
            entry("rebuilt", "1-1", 200),
            entry("same", "1-1", 100),
            entry("upgraded", "2-1", 200),
            entry("older-here", "1-1", 50),
            entry("not-installed", "1-1", 200),
        ]
    }
    installed = {
        e.name: e
        for e in [
            entry("rebuilt", "1-1", 100),
            entry("same", "1-1", 100),
            entry("upgraded", "1-1", 100),
            entry("older-here", "1-1", 100),
            entry("from-arch", "1-1", 100),
        ]
    }
    # Only the same version with a newer build: a newer version is pacman -Syu's anyway
    assert reinstall.rebuilt(repo, installed) == ["rebuilt"]
    assert entry("x", "1-1", 7).builddate == 7
    assert unneeded.parse_desc("%NAME%\nx\n\n%VERSION%\n1-1\n").builddate == 0


def test_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = {
        e.name: e
        for e in [
            entry("devtools", "1:1.5.3-1.1", 200),
            entry("new", "1-1", 200),
            entry("rebuilt", "1-1", 200),
            entry("same", "1-1", 100),
            entry("newer-here", "1-1", 100),
        ]
    }
    here = [
        entry("devtools", "1:1.5.3-1", 100),
        entry("rebuilt", "1-1", 100),
        entry("same", "1-1", 100),
        entry("newer-here", "2-1", 100),
    ]
    monkeypatch.setattr(reinstall, "installed_entries", lambda: {e.name: e for e in here})
    assert reinstall.to_install(["packages/overrides/devtools", "new", "rebuilt", "same"], "ours", repo) == (
        "ours has devtools 1:1.5.3-1.1 already (installed: 1:1.5.3-1)\n"
        "ours has new 1-1 already (not installed on this system)\n"
        "ours has rebuilt 1-1 already (another build of it is installed)\n"
        "To install: sudo pacman -Syu ours/devtools ours/new ours/rebuilt"
    )
    assert reinstall.to_install(["same", "newer-here", "unknown"], "ours", repo) is None
    # up's targets: Arch's packages, which our repository doesn't have, as they are
    system = SimpleNamespace(name="ours", db=None)
    monkeypatch.setattr(reinstall, "SystemRepo", SimpleNamespace(find=lambda: system))
    monkeypatch.setattr(reinstall, "read_database", lambda db: repo)
    assert reinstall.targets_for(["devtools", "same", "firefox"]) == ["ours/devtools", "firefox"]


def test_unnamed_rebuilds() -> None:
    due = {"nginx-mod-lua": "held at nginx=1.30.8", "tool": "libfoo.so=1"}
    assert sync.unnamed_rebuilds(due, {"tool": "rebuild: libfoo.so=1", "nginx-mod-lua": "1-1 -> 1-2"}) is None
    message = sync.unnamed_rebuilds(due, {"tool": "rebuild: libfoo.so=1"})
    assert message is not None and message.endswith("them): nginx-mod-lua (held at nginx=1.30.8)")
