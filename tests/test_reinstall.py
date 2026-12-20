"""Reinstalling what a rebuild changed without a new version."""

from aur_packages import reinstall, unneeded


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
