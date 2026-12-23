"""repo migrate --name: a repository's new name and folder, in one change."""

import subprocess
from pathlib import Path

import pytest

from pkgkiln import build, commit, pacmanconf, repodb, repos, repostate
from pkgkiln import system as system_side
from pkgkiln.repostate import RepoState
from tests.test_repodb import package_file

CONF = """[options]
CacheDir = /var/cache/pacman/pkg

# [aur] isn't this comment
[core]
Include = /etc/pacman.d/mirrorlist

[aur]
SigLevel = Required TrustedOnly
Server = file://{root}/

[options]
VerbosePkgLists
"""


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> build.SystemRepo:
    """A signed repository that belongs to "root", with a package, a state and a pacman.conf."""
    states, staging = tmp_path / "states", tmp_path / "staging"
    for module in (commit, repostate, system_side):
        monkeypatch.setattr(module, "SYSTEM_STATE", states)
    monkeypatch.setattr(system_side, "STAGING", staging)
    staging.mkdir()
    (states / "aur").mkdir(parents=True)
    root = tmp_path / "web" / "aurutils"
    root.mkdir(parents=True)
    database = repodb.Database.load(root / "aur.db.tar.zst")
    database.add(repodb.from_file(package_file(root, "tool", "1-1")))

    def sign(path: Path) -> None:
        Path(f"{path}.sig").write_text("signature")

    for _ in range(2):  # the second leaves .old files
        database.write(sign)
    state = RepoState.load("aur")
    state.explicit = {"tool"}
    state.save()
    conf = tmp_path / "pacman.conf"
    conf.write_text(CONF.format(root=root))
    monkeypatch.setattr(pacmanconf, "PACMAN_CONF", conf)
    monkeypatch.setattr(pacmanconf, "INCLUDES", tmp_path)
    return build.SystemRepo("aur", root, root / "aur.db.tar.zst")


def names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir() if ".pkg.tar" not in path.name}


def database_names(name: str) -> set[str]:
    return {
        f"{name}.{kind}{ending}{signature}"
        for kind in ("db", "files")
        for ending in ("", ".tar.zst")
        for signature in ("", ".sig")
    }


def test_renames_all_of_it(system: build.SystemRepo, tmp_path: Path) -> None:
    target = tmp_path / "web" / "new"
    commit.apply(commit.Change("aur", rename="pkgkiln", folder=str(target)), system)
    # The database and its signatures, nothing left of the old name, no lock either
    assert not system.root.exists() and names(target) == database_names("pkgkiln")
    assert (target / "pkgkiln.db").readlink() == Path("pkgkiln.db.tar.zst")
    assert (target / "pkgkiln.db.sig").read_text() == "signature"
    assert set(repodb.Database.load(target / "pkgkiln.db.tar.zst").packages) == {"tool"}
    assert not (system_side.SYSTEM_STATE / "aur").exists()
    assert RepoState.load("pkgkiln").explicit == {"tool"}
    # Only its section, and only what has to change
    expected = CONF.format(root=system.root).replace("\n[aur]", "\n[pkgkiln]")
    assert pacmanconf.PACMAN_CONF.read_text() == expected.replace(f"{system.root}/", str(target))
    # The next change works under the new name
    renamed = build.SystemRepo("pkgkiln", target, target / "pkgkiln.db.tar.zst")
    commit.apply(commit.Change("pkgkiln", explicit=["other"]), renamed)
    assert RepoState.load("pkgkiln").explicit == {"tool", "other"}


def test_a_served_one_keeps_its_old_names(system: build.SystemRepo, tmp_path: Path) -> None:
    state = RepoState.load("aur")
    state.publish = {"url": "https://example.org/aurutils", "grace": 24}
    state.save()
    (system.root / "aur.asc").write_text("keys")
    (system.root / "aur.conf").write_text("old")
    target = tmp_path / "web" / "pkgkiln"
    commit.apply(commit.Change("aur", rename="pkgkiln", folder=str(target)), system)
    # The old address and names, as clients ask for them, lead to the new database
    for ending in ("db", "db.sig", "files", "files.sig", "asc"):
        assert (system.root / f"aur.{ending}").read_bytes() == (target / f"pkgkiln.{ending}").read_bytes()
    assert (system.root / "tool-1-1-x86_64.pkg.tar.zst").is_file()
    assert not (target / "aur.conf").exists()
    assert "[pkgkiln]\n" in (target / "pkgkiln.conf").read_text()
    assert "Server = https://example.org/pkgkiln\n" in (target / "pkgkiln.conf").read_text()
    assert RepoState.load("pkgkiln").publish == {"url": "https://example.org/pkgkiln", "grace": 24}
    # And still do once the database is written again
    database = repodb.Database.load(target / "pkgkiln.db.tar.zst")
    database.add(repodb.from_file(package_file(target, "second", "1-1")))
    database.write()
    assert set(repodb.Database.load((system.root / "aur.db").resolve()).packages) == {"tool", "second"}


def test_a_folder_that_is_mounted_there_already(system: build.SystemRepo, tmp_path: Path) -> None:
    """Two paths of the same folder, like two mounts of it: only pacman.conf changes."""
    second = tmp_path / "second"
    second.symlink_to(system.root)
    commit.apply(commit.Change("aur", folder=str(second)), system)
    assert system.root.is_dir() and names(system.root) >= database_names("aur")
    assert (
        f"[aur]\nSigLevel = Required TrustedOnly\nServer = file://{second}\n"
        in pacmanconf.PACMAN_CONF.read_text()
    )


def test_refuses_before_changing_anything(system: build.SystemRepo, tmp_path: Path) -> None:
    before, conf = names(system.root), pacmanconf.PACMAN_CONF.read_text()

    def refused(match: str, name: str = "pkgkiln", folder: str = "") -> None:
        with pytest.raises(build.BuildError, match=match):
            commit.apply(commit.Change("aur", rename=name, folder=folder), system)
        assert names(system.root) == before and pacmanconf.PACMAN_CONF.read_text() == conf
        assert RepoState.load("aur").explicit == {"tool"}

    for name in ("../etc", "a b", "options", "-x"):
        refused("isn't a name", name)
    refused("called that already", "aur")
    refused("is there already", folder=str(tmp_path / "staging"))
    refused("isn't an absolute path", folder="new")
    (system_side.SYSTEM_STATE / "pkgkiln").mkdir()
    refused("There is a repository pkgkiln")
    (system_side.SYSTEM_STATE / "pkgkiln").rmdir()
    staged = system_side.staging("aur")
    staged.mkdir()
    built = package_file(staged, "tool", "2-1")
    refused("publish them first")
    built.unlink()
    # Its section in a file pacman.conf includes
    conf = conf.replace("[aur]\nSig", "[custom]\nSig")
    pacmanconf.PACMAN_CONF.write_text(conf)
    refused(r"one section \[aur\]")


def test_command(
    system: build.SystemRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    changes: list[commit.Change] = []
    monkeypatch.setattr(build.SystemRepo, "find", lambda *_: system)
    monkeypatch.setattr(commit, "commit", lambda change, _: changes.append(change))
    assert repos.run_migrate("", "", True, "pkgkiln") == 0 and not changes
    assert "Renaming aur" in capsys.readouterr().err
    assert repos.run_migrate("", "", False, "pkgkiln", "/srv/new") == 0
    assert (changes[0].rename, changes[0].folder) == ("pkgkiln", "/srv/new")
    # What root's side refuses, it has said itself
    monkeypatch.setattr(commit, "commit", lambda *_: subprocess.run(["false"], check=True))
    assert repos.run_migrate("", "", False, "pkgkiln") == 1


def test_no_repository_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUR_REPO", raising=False)
    monkeypatch.setattr(build, "local_repositories", dict)
    with pytest.raises(build.BuildError, match="repo init creates one"):
        build.SystemRepo.find()
