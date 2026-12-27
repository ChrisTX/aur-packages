"""The repo commands, on a repository in a temporary folder."""

import io
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from pkgkiln import build, overrides, pacmanconf, repodb, repokeys, repos, signing, style
from pkgkiln import system as system_side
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


def test_list_on_a_terminal(
    system: build.SystemRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database = repodb.Database.load(system.db)
    description = ["Detached debugging symbols for tool"]
    for name, base in (("tool-debug", "tool"), ("gone-debug", "gone")):
        database.add(
            repodb.from_file(package_file(system.root, name, "2-1", base=[base], pkgdesc=description))
        )
    database.write()
    assert repos.run_mark(["tool"], True, from_installed=True) == 0
    capsys.readouterr()
    monkeypatch.setattr(repos, "installed_versions", lambda: {"app": "1-1", "tool": "1-1"})
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("NO_COLOR", "1")
    assert repos.run_list(False, False) == 0
    # The version installed where it's another one; tool-debug goes with tool, gone-debug has none
    *table, totals = capsys.readouterr().out.splitlines()
    assert totals == "7 packages: 2 explicit, 2 dependency, 2 unneeded, 1 debug packages (not shown)"
    assert [line.split() for line in table] == [
        ["Package", "Version", "Installed", "Reason"],
        ["app", "1-1", "yes", "explicit"],
        ["gone-debug", "2-1", "-", "unneeded"],
        ["lib", "0.9-2", "-", "dependency"],
        ["lib-docs", "0.9-2", "-", "dependency"],
        ["orphan", "1-1", "-", "unneeded"],
        ["tool", "2-1", "1-1", "explicit"],
    ]
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "xterm")
    assert repos.run_list(True, False) == 0
    assert f"{style.paint('app', style.BOLD)} " in capsys.readouterr().out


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


def test_autoremove_keeps_the_installed(system: build.SystemRepo, capsys: pytest.CaptureFixture[str]) -> None:
    # As after a sync NAME, which marks NAME alone: app is installed, but nobody marked it
    assert repos.run_mark(["tool"], True) == 0
    capsys.readouterr()
    assert repos.run_list(False, False) == 0
    assert "app 1-1 (installed)\nlib 0.9-2 (dependency)" in capsys.readouterr().out
    assert repos.run_autoremove(dry_run=False) == 0
    out, err = capsys.readouterr()
    assert out == "orphan 1-1\n"
    assert "Keeping 1 packages installed here that aren't explicit, with what they need: app (" in err
    assert sorted(repodb.Database.load(system.db).packages) == ["app", "lib", "lib-docs", "tool"]


def test_autoremove_refuses_without_explicit_packages(
    system: build.SystemRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    # A state without a mark, as after a review, isn't a list of explicit packages
    assert repos.run_mark(["tool"], True) == 0 and repos.run_mark(["tool"], False) == 0
    assert RepoState.load("aur").exists
    assert repos.run_autoremove(dry_run=False) == 1
    assert len(repodb.Database.load(system.db).packages) == 5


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
    assert "isn't signed" in err and "pacman-key" not in err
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
    # Keyrings of their own, never the user's: the repository's key, a signer it certified, and a key
    # it didn't
    homes = [tmp_path / name for name in ("repo", "signer", "stranger")]
    try:
        fingerprint = repokeys.generate(homes[0], "repo@example.org")
        signer = repokeys.generate(homes[1], "signer@example.org")
        stranger = repokeys.generate(homes[2], "stranger@example.org")
        repokeys.import_key(homes[0], repokeys.export(homes[1], [signer]))
        repokeys.certify(homes[0], fingerprint, signer)
        armoured = repokeys.export(homes[0], [fingerprint, signer]) + repokeys.export(homes[2], [stranger])
    finally:
        for home in homes:
            subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=False)

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(armoured.encode()))
    assert repos.run_use("aur", "https://repo.example.org/aur", "0" * 40, dry_run=True) == 1
    assert "not 0000" in capsys.readouterr().err
    assert repos.run_use("aur", "https://repo.example.org/aur", fingerprint.lower(), dry_run=True) == 0
    out, err = capsys.readouterr()
    # The repository's key and the signer it certified, not the stranger
    assert f"Would add and locally sign {fingerprint} {signer}," in out
    assert "Server = https://repo.example.org/aur" in out
    assert f"Leaving out {stranger}" in err
    assert repos.run_use("", "https://x", fingerprint, dry_run=True) == 2


def test_publish_points_out_the_default_name(
    system: build.SystemRepo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    said = "every repository gets by default"
    assert repos.run_publish("https://example.org/a", None, None, False) == 0
    assert said not in capsys.readouterr().err
    monkeypatch.setattr(repos, "DEFAULT_NAME", system.name)
    # Once for each address, not whenever it's run again
    for url, expected in (("https://example.org/b", True), ("https://example.org/b", False)):
        assert repos.run_publish(url, None, None, False) == 0
        assert (said in capsys.readouterr().err) == expected


def test_client_steps() -> None:
    steps = repos.client_steps("ours", "https://example.org/ours", ["A" * 40, "B" * 40])
    commands = [line.strip() for line in steps.splitlines() if line.startswith("  ")]
    assert commands == [
        "curl -fO https://example.org/ours/ours.asc",
        "sudo pacman-key --add ours.asc",
        f"sudo pacman-key --lsign-key {'A' * 40}",
        f"sudo pacman-key --lsign-key {'B' * 40}",
        "[ours]",
        "SigLevel = Required",
        "Server = https://example.org/ours",
    ]


def test_clean_of_a_root_repository_leaves_the_result_to_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    system = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
    monkeypatch.setattr(build.SystemRepo, "remove_unlisted", lambda self: [])
    assert repos.run_clean() == 0
    assert "has no files its database doesn't list" in capsys.readouterr().err
    monkeypatch.setattr(system_side, "system_repository", lambda name: True)
    assert repos.run_clean() == 0
    assert capsys.readouterr().err == ""


def test_order_of_the_repositories() -> None:
    assert overrides.order_problem("ours", ["ours", "core", "extra"]) == ""
    # Only Arch Linux's matter, and one pacman.conf doesn't have has no place
    assert overrides.order_problem("ours", ["other", "ours", "core"]) == ""
    assert overrides.order_problem("ours", ["core", "extra"]) == ""
    problem = overrides.order_problem("ours", ["other", "core-testing", "core", "ours", "extra"])
    assert problem.endswith("move it above [core-testing]")


def test_use_includes_it_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "repo"
    try:
        fingerprint = repokeys.generate(home, "repo@example.org")
        armoured = repokeys.export(home, [fingerprint])
    finally:
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=False)
    conf, include = tmp_path / "pacman.conf", tmp_path / "pkgkiln-ours.conf"
    before = "[options]\nSigLevel = Required DatabaseOptional\n\n[core]\nServer = https://example.org/core\n"
    conf.write_text(before)
    monkeypatch.setattr(pacmanconf, "PACMAN_CONF", conf)
    monkeypatch.setattr(pacmanconf, "INCLUDES", tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(armoured.encode()))
    monkeypatch.setattr(repos, "as_root", lambda command: None)
    monkeypatch.setattr(repos, "install_as_root", lambda text, path: path.write_text(text))
    monkeypatch.setattr(overrides, "repositories", lambda: ["ours", "core"])

    def use(url: str, *, dry_run: bool = False, replace: bool = False, status: int = 0) -> str:
        assert repos.run_use("ours", url, fingerprint, dry_run, replace) == status
        captured = capsys.readouterr()
        return captured.out + captured.err

    assert "above [core]" in use("https://example.org/a", dry_run=True)
    assert conf.read_text() == before and not include.exists()
    assert "above [core]" in use("https://example.org/a")
    added = before.replace("[core]", f"Include = {include}\n\n[core]")
    assert conf.read_text() == added
    # Again changes nothing
    section = include.read_text()
    assert "Added" not in use("https://example.org/a/")
    assert conf.read_text() == added and include.read_text() == section
    # Another address may be another person's repository
    assert "already, from https://example.org/a." in use("https://example.org/b", status=1)
    assert include.read_text() == section
    # Replaced on purpose, only our file changes
    assert "Added" not in use("https://example.org/b", replace=True)
    assert conf.read_text() == added and "Server = https://example.org/b\n" in include.read_text()
