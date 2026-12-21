"""The repo commands, on a repository in a temporary folder."""

import io
import re
import subprocess
import urllib.request
from pathlib import Path

import pytest

from pkgkiln import build, repodb, repos, signing
from pkgkiln.repostate import RepoState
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
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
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


def test_publish_and_the_grace_period(
    system: build.SystemRepo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert repos.run_publish("ftp://nope", None, None, False) == 2
    assert repos.run_publish("https://repo.example.org/aur/", 2, "nginx", False) == 0
    out, err = capsys.readouterr()
    assert "location /aur/ {" in out and f"alias {system.root}/;" in out
    assert "isn't signed" in err
    assert (system.root / "aur.conf").read_text() == (
        "[aur]\nSigLevel = Required\nServer = https://repo.example.org/aur\n"
    )
    state = RepoState.load("aur")
    assert state.published and state.grace == 2 * 3600
    # Served: a removed package's file stays for clients with the database they synced last
    assert system.remove(["orphan"], signing=False) == ["orphan"]
    orphan = system.root / "orphan-1-1-x86_64.pkg.tar.zst"
    assert orphan.exists()
    assert "orphan-1-1-x86_64.pkg.tar.zst" in RepoState.load("aur").unlisted
    # Within the grace period clean keeps it, after it the file goes
    assert system.remove_unlisted() == []
    state = RepoState.load("aur")
    state.unlisted["orphan-1-1-x86_64.pkg.tar.zst"] -= 3 * 3600
    state.save()
    assert system.remove_unlisted() == [orphan]
    assert RepoState.load("aur").unlisted == {}


def test_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A key of a keyring of its own, never the user's
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--passphrase", ""]
    subprocess.run(
        [*gpg, "--quick-gen-key", "repo@example.org", "ed25519", "sign", "never"],
        check=True,
        capture_output=True,
    )
    armoured = subprocess.run(
        [*gpg, "--export", "--armor"], check=True, capture_output=True, text=True
    ).stdout
    listing = subprocess.run(
        [*gpg, "--with-colons", "--list-keys"], check=True, capture_output=True, text=True
    ).stdout
    # The first 40 hexadecimal digits of the listing: the primary key's fingerprint (its key ID has 16)
    match = re.search(r":([0-9A-F]{40}):", listing)
    assert match
    fingerprint = match[1]

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(armoured.encode()))
    assert repos.run_use("aur", "https://repo.example.org/aur", "0" * 40, dry_run=True) == 1
    assert "not 0000" in capsys.readouterr().err
    assert repos.run_use("aur", "https://repo.example.org/aur", fingerprint.lower(), dry_run=True) == 0
    assert "Server = https://repo.example.org/aur" in capsys.readouterr().out
    assert repos.run_use("", "https://x", fingerprint, dry_run=True) == 2
