"""The copy of the sync databases, with a pacman of the tests' own."""

import os
from pathlib import Path

import pytest

from pkgkiln import syncdb


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The system's DBPath, and programs instead of pacman's."""
    host = tmp_path / "host"
    (host / "local").mkdir(parents=True)
    (host / "sync").mkdir()
    (host / "sync" / "core.db").write_text("old")
    programs = tmp_path / "bin"
    programs.mkdir()
    for name, script in {
        "pacman-conf": f"echo {host}/",
        "fakeroot": 'shift; exec "$@"',
        "pacman": """
case "$1" in
  -Sy) [ -z "$FAIL" ] || { echo "error: no network" >&2; exit 1; }
    mkdir -p "$5/sync"; echo new > "$5/sync/core.db" ;;
  -Qu) printf '%s\\n' 'glibc 2.42-1 -> 2.43-1' 'linux 6-1 -> 7-1 [ignored]' 'nginx 1:1.30-1 -> 1:1.31-1' ;;
esac""",
    }.items():
        (programs / name).write_text(f"#!/bin/sh\n{script}\n")
        (programs / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("FAIL", raising=False)
    return host


def test_refresh(system: Path) -> None:
    copy = syncdb.refresh()
    assert copy == syncdb.own() != system
    assert (copy / "sync" / "core.db").read_text() == "new\n"
    assert (copy / "local").resolve() == system / "local"
    # The system's stay as they were
    assert (system / "sync" / "core.db").read_text() == "old"
    # An interrupted run's lock doesn't stop the next
    (copy / "db.lck").touch()
    assert syncdb.refresh() == copy
    assert not (copy / "db.lck").exists()


def test_refresh_without_a_network(
    system: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAIL", "1")
    # Nothing of its own yet
    assert syncdb.refresh() == system
    assert "couldn't refresh the sync databases: error: no network" in capsys.readouterr().err
    monkeypatch.delenv("FAIL")
    copy = syncdb.refresh()
    monkeypatch.setenv("FAIL", "1")
    # Whichever is newer
    os.utime(system / "sync" / "core.db", (1, 1))
    assert syncdb.refresh() == copy
    os.utime(copy / "sync" / "core.db", (0, 0))
    assert syncdb.refresh() == system


def test_updates(system: Path) -> None:
    assert syncdb.updates(system) == [
        {"name": "glibc", "old": "2.42-1", "new": "2.43-1"},
        {"name": "nginx", "old": "1:1.30-1", "new": "1:1.31-1"},
    ]
