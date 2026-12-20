"""The repo commands, on a repository in a temporary folder."""

from pathlib import Path

import pytest

from aur_packages import build, repodb, repos, signing
from aur_packages.repostate import RepoState
from tests.test_repodb import package_file


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> build.SystemRepo:
    """A repository: app needs lib to run, lib-split also has lib-docs, tool and orphan stand alone."""
    root = tmp_path / "repo"
    root.mkdir()
    files = [
        package_file(root, "app", "1-1", depend=["lib>=0.9"]),
        package_file(root, "lib", "0.9-2", base=["lib-split"]),
        package_file(root, "lib-docs", "0.9-2", base=["lib-split"]),
        package_file(root, "tool", "2-1"),
        package_file(root, "orphan", "1-1"),
    ]
    database = repodb.Database.load(root / "aur.db.tar.zst")
    for file in files:
        database.add(repodb.from_file(file))
    with repodb.locked(database.path):
        database.write()
    system = build.SystemRepo("aur", root, root / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls: system))
    monkeypatch.setattr(repos, "installed_packages", lambda: {"app", "pacman"})
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return system


def test_list_and_mark(system: build.SystemRepo, capsys: pytest.CaptureFixture[str]) -> None:
    assert repos.run_list(False, False) == 0
    out, err = capsys.readouterr()
    assert "app 1-1 (dependency)" in out and "no explicit packages yet" in err
    # The installed ones of the repository, and one more by name
    assert repos.run_mark(["tool"], True, from_installed=True) == 0
    assert RepoState.load("aur").explicit == {"app", "tool"}
    assert repos.run_mark(["nope"], True) == 1
    assert "Not in aur: nope" in capsys.readouterr().err
    capsys.readouterr()
    assert repos.run_list(False, True) == 0
    assert capsys.readouterr().out == "orphan 1-1 (unneeded)\n"
    assert repos.run_mark(["tool"], False) == 0
    assert RepoState.load("aur").explicit == {"app"}


def test_autoremove(system: build.SystemRepo, capsys: pytest.CaptureFixture[str]) -> None:
    # Without explicit packages it would take out everything: it refuses
    assert repos.run_autoremove(dry_run=False) == 1
    assert "would take out everything" in capsys.readouterr().err
    assert repos.run_mark([], True, from_installed=True) == 0
    capsys.readouterr()
    assert repos.run_autoremove(dry_run=True) == 0
    assert capsys.readouterr().out == "orphan 1-1\ntool 2-1\n"
    assert (system.root / "tool-2-1-x86_64.pkg.tar.zst").exists()
    assert repos.run_autoremove(dry_run=False) == 0
    left = repodb.Database.load(system.db).packages
    # lib-docs stays with lib, the other package of its pkgbase
    assert sorted(left) == ["app", "lib", "lib-docs"]
    assert not (system.root / "tool-2-1-x86_64.pkg.tar.zst").exists()
    assert not (system.root / "orphan-1-1-x86_64.pkg.tar.zst").exists()


def test_autoremove_signs_a_signed_database(
    system: build.SystemRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    (system.root / "aur.db.sig").write_text("signed")
    signed: list[str] = []
    monkeypatch.setattr(signing, "sign", lambda path: signed.append(path.name))
    assert repos.run_mark(["app"], True) == 0
    assert repos.run_autoremove(dry_run=False) == 0
    assert signed == [".tmp.aur.db.tar.zst", ".tmp.aur.files.tar.zst"]
