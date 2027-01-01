"""Changes of the system repository: applying them, in-process or through sudo, and finding it."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import build, commit, repodb
from pkgkiln import system as system_side
from pkgkiln.repostate import RepoState
from tests.test_repodb import package_file


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> build.SystemRepo:
    """An unsigned repository with one package, and a state of the running user's."""
    root = tmp_path / "repo"
    root.mkdir()
    database = repodb.Database.load(root / "aur.db.tar.zst")
    database.add(repodb.from_file(package_file(root, "old", "1-1")))
    with repodb.locked(database.path):
        database.write()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return build.SystemRepo("aur", root, root / "aur.db.tar.zst")


def test_apply(system: build.SystemRepo, tmp_path: Path) -> None:
    built = tmp_path / "built"
    built.mkdir()
    new = package_file(built, "new", "2-1")
    change = commit.Change(
        "aur",
        add=[new],
        remove=["old"],
        reviewed={"new": {"commit": "abc", "maintainers": ["someone"]}},
        vcs={"new-git": {"git+https://example.org/new": "def"}},
        explicit=["new"],
        by="alice",
    )
    result = commit.apply(change, system)
    assert (result.added, result.removed) == (["new"], ["old"])
    assert sorted(repodb.Database.load(system.db).packages) == ["new"]
    assert (system.root / new.name).is_file()
    assert not (system.root / "old-1-1-x86_64.pkg.tar.zst").exists()
    state = RepoState.load("aur")
    # Who approved a review is recorded with it
    assert state.reviewed["new"] == {"commit": "abc", "maintainers": ["someone"], "by": "alice"}
    assert state.vcs == {"new-git": {"git+https://example.org/new": "def"}}
    assert state.explicit == {"new"}


def test_a_rebuild_drops_the_cached_build(
    system: build.SystemRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pacman would take the cached file of the build before for a rebuild at the same version."""
    cache, built = tmp_path / "cache", tmp_path / "built"
    cache.mkdir()
    built.mkdir()
    monkeypatch.setattr(system_side, "pacman_caches", lambda: [cache, system.root, tmp_path / "missing"])
    rebuilt, same = package_file(built, "old", "1-1"), package_file(built, "same", "1-1")
    stale = cache / rebuilt.name
    stale.write_bytes(b"the build before")
    Path(f"{stale}.sig").write_bytes(b"its signature")
    (cache / same.name).write_bytes(same.read_bytes())
    other = cache / "other-1-1-any.pkg.tar.zst"
    other.write_bytes(b"not ours")
    commit.apply(commit.Change("aur", add=[rebuilt, same]), system)
    assert sorted(path.name for path in cache.iterdir()) == sorted([other.name, same.name])
    # The repository's folder can be one of pacman's caches itself
    assert (system.root / rebuilt.name).is_file()


def test_apply_refuses_unsigned_packages_for_a_signed_database(
    system: build.SystemRepo, tmp_path: Path
) -> None:
    (system.root / "aur.db.sig").write_bytes(b"signature")
    unsigned = package_file(tmp_path, "new", "2-1")
    with pytest.raises(build.BuildError, match="isn't"):
        commit.apply(commit.Change("aur", add=[unsigned]), system)


def test_manifest_round_trip() -> None:
    change = commit.Change("aur", add=[Path("/x/a-1-1-any.pkg.tar.zst")], remove=["b"], clean=True, by="bob")
    assert commit.Change.from_manifest(json.loads(json.dumps(change.manifest()))) == change


def test_commit_in_process_or_through_sudo(
    system: build.SystemRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit.commit(commit.Change("aur", explicit=["old"]), system)
    assert RepoState.load("aur").explicit == {"old"}
    # A repository the running user can't write: staged, and applied by root's side through sudo
    monkeypatch.setattr(commit, "writable", lambda repository: False)
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        staging = Path(command[-1])
        calls.append((command, json.loads((staging / commit.MANIFEST).read_text())))
        assert sorted(path.name for path in staging.iterdir()) == [
            commit.MANIFEST,
            "new-2-1-x86_64.pkg.tar.zst",
        ]
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    new = package_file(tmp_path, "new", "2-1")
    commit.commit(commit.Change("aur", add=[new], by="alice"), system)
    ((command, manifest),) = calls
    assert command[:-1] == ["sudo", "/usr/bin/pkgkiln", "repo", "commit"]
    # The staged files by name only: root's side takes them from the staging folder
    assert manifest["add"] == ["new-2-1-x86_64.pkg.tar.zst"]
    assert manifest["by"] == "alice"


def test_run_commit_applies_the_staging_folder(
    system: build.SystemRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
    staging = tmp_path / "staging"
    staging.mkdir()
    package_file(staging, "new", "2-1")
    elsewhere = package_file(tmp_path, "other", "1-1")
    # A path outside the staging folder is taken by its name, from the folder
    manifest = {"repository": "aur", "add": ["new-2-1-x86_64.pkg.tar.zst"], "by": "alice"}
    (staging / commit.MANIFEST).write_text(json.dumps(manifest))
    assert commit.run_commit(staging) == 0
    assert "new" in repodb.Database.load(system.db).packages
    manifest["add"] = [str(elsewhere)]
    (staging / commit.MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(FileNotFoundError):
        commit.run_commit(staging)


def test_run_commit_refuses_what_it_does_not_know(
    system: build.SystemRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A change of a newer pkgkiln's, whose new field would be lost."""
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
    manifest = {"repository": "aur", "remove": ["old"], "later": ["something"]}
    (tmp_path / commit.MANIFEST).write_text(json.dumps(manifest))
    assert commit.run_commit(tmp_path) == 1
    assert "too old for this change (later)" in capsys.readouterr().err
    assert "old" in repodb.Database.load(system.db).packages
    # A new field that's empty changes nothing
    (tmp_path / commit.MANIFEST).write_text(json.dumps({**manifest, "later": []}))
    assert commit.run_commit(tmp_path) == 0


def test_run_commit_as_root_only_from_the_installed_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    # This module is a checkout's, owned by the user who runs the tests
    assert commit.run_commit(tmp_path) == 1
    assert "only from the installed package" in capsys.readouterr().err


def test_find(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = tmp_path / "aur"
    repo.mkdir()
    (repo / "aur.db.tar.zst").write_bytes(b"")
    (repo / "aur.db").symlink_to("aur.db.tar.zst")
    servers = {
        "core": "https://mirror/core/os/x86_64",
        "aur": f"file://{repo}/",
        "other": f"file://{tmp_path}",
    }

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command == ["pacman-conf", "--repo-list"]:
            return subprocess.CompletedProcess(command, 0, "core\naur\nother\n")
        name = command[1].removeprefix("--repo=")
        return subprocess.CompletedProcess(command, 0, servers[name] + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("AUR_REPO", raising=False)
    assert build.local_repositories() == {"aur": repo.resolve(), "other": tmp_path.resolve()}
    # Two local repositories: one has to be named
    with pytest.raises(build.BuildError, match="AUR_REPO"):
        build.SystemRepo.find()
    found = build.SystemRepo.find("aur")
    assert (found.name, found.root, found.db) == ("aur", repo.resolve(), (repo / "aur.db.tar.zst").resolve())
    monkeypatch.setenv("AUR_REPO", "aur")
    assert build.SystemRepo.find().name == "aur"
    with pytest.raises(build.BuildError, match="isn't a repository"):
        build.SystemRepo.find("core")


def test_signing_waits_for_the_person(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The passphrase's prompt gives up after a minute: asked again on a terminal, not without one."""
    tries: list[str] = []

    def sign(path: Path) -> None:
        tries.append(path.name)
        if len(tries) < 3:
            raise subprocess.CalledProcessError(2, ["gpg"])

    monkeypatch.setattr(commit.signing_module, "sign", sign)  # type: ignore[attr-defined]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(subprocess.CalledProcessError):
        commit.sign_packages([tmp_path / "a"])
    tries.clear()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("GPG_TTY", "/dev/pts/0")
    monkeypatch.setattr(sys.stdin, "fileno", lambda: 0, raising=False)
    monkeypatch.setattr(os, "ttyname", lambda descriptor: "/dev/pts/1")
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    commit.sign_packages([tmp_path / "a", tmp_path / "b"])
    assert tries == ["a", "a", "a", "b"]
    tries.clear()
    monkeypatch.setattr("builtins.input", lambda prompt: "q")
    with pytest.raises(subprocess.CalledProcessError):
        commit.sign_packages([tmp_path / "a"])
    assert tries == ["a"]


def test_files_everyone_can_read(
    system: build.SystemRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build at the same version as one an owner's umask kept from everyone else."""
    built = tmp_path / "built"
    built.mkdir()
    new = package_file(built, "new", "2-1")
    Path(f"{new}.sig").write_bytes(b"new signature")
    Path(f"{new}.sig").chmod(0o600)
    earlier = system.root / f"{new.name}.sig"
    earlier.write_bytes(b"signature")
    other = system.root / "old-1-1-x86_64.pkg.tar.zst.sig"
    other.write_bytes(b"signature")
    for path in (earlier, other):
        path.chmod(0o640)
    commit.apply(commit.Change("aur", add=[new]), system)
    assert earlier.read_bytes() == b"new signature" and earlier.stat().st_mode & 0o777 == 0o644
    assert not list(system.root.glob(".*.new"))
    # The others only in a repository that belongs to root, not in someone's own
    assert other.stat().st_mode & 0o777 == 0o640
    monkeypatch.setattr(commit, "SYSTEM_STATE", tmp_path / "system")
    (tmp_path / "system" / "aur").mkdir(parents=True)
    commit.apply(commit.Change("aur", explicit=["new"]), system)
    assert other.stat().st_mode & 0o777 == 0o644


def test_an_edit_dropped_lowers_the_version(system: build.SystemRepo, tmp_path: Path) -> None:
    built = tmp_path / "built"
    built.mkdir()
    commit.apply(commit.Change("aur", add=[package_file(built, "tool", "2-1")]), system)
    older = commit.Change("aur", add=[package_file(built, "tool", "1-1")])
    # An older build isn't published by accident
    assert commit.apply(older, system).added == []
    assert repodb.Database.load(system.db).packages["tool"].version == "2-1"
    commit.apply(commit.Change("aur", reviewed={"tool": {"commit": "a", "unbuilt": True}}), system)
    assert commit.apply(older, system).added == ["tool"]
    assert repodb.Database.load(system.db).packages["tool"].version == "1-1"


def test_entries_a_newer_build_leaves_behind(system: build.SystemRepo, tmp_path: Path) -> None:
    built = tmp_path / "built"
    built.mkdir()
    names = ("lua", "lua51", "lua52", "lua-debug")
    first = [package_file(built, name, "1-1", base=["lua"]) for name in names]
    other = package_file(built, "other", "1-1")
    commit.apply(commit.Change("aur", add=[*first, other], explicit=["lua", "lua51"]), system)
    for name in ("lua", "lua-debug", "other"):
        (system.root / f"{name}-1-1-x86_64.pkg.tar.zst").unlink()
    # The same version again: what's missing can still be built
    commit.apply(commit.Change("aur", add=[first[1]]), system)
    assert set(repodb.Database.load(system.db).packages) == {"old", "other", *names}
    # A newer one with lua51 only: lua52's file can still be installed, other is another pkgbase
    newer = package_file(built, "lua51", "1-1.1", base=["lua"])
    result = commit.apply(commit.Change("aur", add=[newer]), system)
    assert result.removed == ["lua", "lua-debug"]
    assert set(repodb.Database.load(system.db).packages) == {"old", "other", "lua51", "lua52"}
    assert RepoState.load("aur").explicit == {"lua51"}
