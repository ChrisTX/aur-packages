"""The system side: the build user, its folders and system files, and where only installed code runs."""

import contextlib
import os
import pty
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import launcher, review, system
from pkgkiln.workcopy import WorkCopy

ROOT = Path(__file__).resolve().parent.parent


def test_as_build_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    monkeypatch.setattr(system, "running_as_build_user", lambda: False)
    assert system.as_build_user(["git", "fetch"]) == [
        "sudo",
        "-u",
        "pkgkiln",
        "--",
        "sh",
        "-c",
        system.IN_FOLDER,
        "/var/lib/pkgkiln/home",
        "git",
        "fetch",
    ]
    monkeypatch.setenv("AUR_PACMAN_AUTH", "doas")
    assert system.as_build_user(["git"]) == [
        "doas",
        "-u",
        "pkgkiln",
        "--",
        "sh",
        "-c",
        system.IN_FOLDER,
        "/var/lib/pkgkiln/home",
        "git",
    ]
    # The build user itself runs it as it is
    monkeypatch.setattr(system, "running_as_build_user", lambda: True)
    assert system.as_build_user(["git"]) == ["git"]


def test_system_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "SYSTEM_STATE", tmp_path)
    assert not system.system_repository("aur")
    (tmp_path / "aur").mkdir()
    assert system.system_repository("aur")


def test_git_names_the_clone_safe(tmp_path: Path) -> None:
    assert system.git(tmp_path, "log") == [
        "git",
        "-c",
        f"safe.directory={tmp_path}",
        "-C",
        str(tmp_path),
        "log",
    ]


def test_installed_module(tmp_path: Path) -> None:
    # This checkout's code, and a folder of the user's, aren't the installed package's
    assert not system.installed_module()
    assert not system.installed_module(tmp_path)
    assert not launcher.installed(tmp_path)


def test_launcher_refuses_a_checkouts_code_as_root_or_the_build_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert launcher.runs_installed_code_only()
    monkeypatch.setattr(os, "geteuid", lambda: 4242)
    monkeypatch.setattr(
        pwd, "getpwuid", lambda uid: pwd.struct_passwd(("pkgkiln", "x", uid, uid, "", "/", ""))
    )
    assert launcher.runs_installed_code_only()
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: pwd.struct_passwd(("alice", "x", uid, uid, "", "/", "")))
    assert not launcher.runs_installed_code_only()
    # This test's own module is a checkout's: run as the build user, the launcher stops
    monkeypatch.setattr(
        pwd, "getpwuid", lambda uid: pwd.struct_passwd(("pkgkiln", "x", uid, uid, "", "/", ""))
    )
    monkeypatch.setattr(sys, "argv", ["pkgkiln", "sync"])
    with pytest.raises(SystemExit, match="only the installed package runs"):
        launcher.main()


def test_root_runs_the_check_of_pacmans_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import rebuild

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(launcher, "installed", lambda folder: True)
    monkeypatch.setattr(rebuild, "run_check", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["pkgkiln", "rebuild-check"])
    umask = os.umask(0o022)
    try:
        assert launcher.main() == 0
        # Nothing else, and not with arguments either
        for arguments in (["rebuild-check", "x"], ["sync"], ["status"]):
            monkeypatch.setattr(sys, "argv", ["pkgkiln", *arguments])
            with pytest.raises(SystemExit, match="doesn't run as root"):
                launcher.main()
    finally:
        os.umask(umask)


def test_review_shell_reads_an_extracted_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = tmp_path / "clone"
    clone.mkdir()
    git = ["git", "-C", str(clone), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / "PKGBUILD").write_text("pkgname=x\n")
    subprocess.run([*git, "add", "PKGBUILD"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    seen = tmp_path / "seen"
    script = tmp_path / "shell"
    script.write_text(f"#!/bin/sh\nls > {seen}\n")
    script.chmod(0o755)
    monkeypatch.setenv("SHELL", str(script))
    (tmp_path / "copy").mkdir()
    review.shell(WorkCopy(tmp_path / "copy", clone, head, None))
    assert seen.read_text() == "PKGBUILD\n"
    # Nothing was written into the clone: no worktree of the review left in it
    assert not (clone / ".git" / "worktrees").exists()


def entries(path: Path) -> list[list[str]]:
    return [line.split() for line in path.read_text().splitlines() if line and not line.startswith("#")]


def test_system_files() -> None:
    users = entries(ROOT / "system" / "pkgkiln.sysusers")
    assert users == [["u", "pkgkiln", "-", '"pkgkiln', "build", 'user"', "/var/lib/pkgkiln/home"]]
    folders = {
        path: (mode, owner)
        for kind, path, mode, owner, group, age in entries(ROOT / "system" / "pkgkiln.tmpfiles")
    }
    # The build user's home is there, only its own, and so is the folder of the AUR's clones
    assert folders["/var/lib/pkgkiln/home"] == ("0700", "pkgkiln")
    assert folders[str(system.AUR_CLONES)] == ("0755", "pkgkiln")
    # Root's for the repositories' state
    assert folders["/var/lib/pkgkiln/repos"] == ("0755", "root")
    assert all(re.fullmatch(r"0[0-7]{3}", mode) for mode, _ in folders.values())


@pytest.mark.skipif(shutil.which("visudo") is None, reason="visudo isn't installed (sudo)")
def test_sudoers_parses() -> None:
    result = subprocess.run(
        ["visudo", "-c", "-f", str(ROOT / "system" / "pkgkiln.sudoers")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.access(ROOT / "system" / "pkgkiln.sudoers", os.R_OK)


def test_the_build_users_files_are_readable(tmp_path: Path) -> None:
    """Whatever the person's umask, which sudo keeps: IN_FOLDER, as as_build_user runs commands."""
    command = ["sh", "-c", system.IN_FOLDER, str(tmp_path), "touch", "a file"]
    subprocess.run(command, check=True, umask=0o077)
    assert (tmp_path / "a file").stat().st_mode & 0o777 == 0o644


def test_registry_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    monkeypatch.setattr(system, "running_as_build_user", lambda: False)
    monkeypatch.setattr(system, "REGISTRY_CLONES", tmp_path)
    commands: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="no remote"):
        system.registry_clone("ours", "")
    # A clone the person can't read isn't taken for a registry without packages
    (tmp_path / "ours").mkdir(mode=0)
    with pytest.raises(RuntimeError, match="Can't read"):
        system.registry_clone("ours", "https://example.org/r.git")
    (tmp_path / "ours").chmod(0o755)
    commands.clear()
    assert system.registry_clone("ours", "https://example.org/r.git") == tmp_path / "ours"
    assert commands == [
        [
            "sudo",
            "-u",
            "pkgkiln",
            "--",
            "sh",
            "-c",
            system.IN_FOLDER,
            "/var/lib/pkgkiln/home",
            "git",
            "clone",
            "--quiet",
            "https://example.org/r.git",
            str(tmp_path / "ours"),
        ]
    ]
    # One that's there: fetched, and its remote's current commit checked out
    (tmp_path / "ours" / ".git").mkdir(parents=True)
    commands.clear()
    system.registry_clone("ours", "https://example.org/r.git")
    assert [command[8:] for command in commands] == [
        system.git(tmp_path / "ours", "fetch", "--quiet", "origin"),
        system.git(tmp_path / "ours", "checkout", "--quiet", "--force", "--detach", "origin/HEAD"),
    ]


def test_registry_config(tmp_path: Path) -> None:
    from pkgkiln import registry

    assert (registry.load(tmp_path).name, registry.load(tmp_path).remote) == ("ours", "")
    (tmp_path / "pkgkiln.toml").write_text(
        '[registry]\nname = "theirs"\nremote = "https://example.org/r.git"\n'
    )
    assert (registry.load(tmp_path).name, registry.load(tmp_path).remote) == (
        "theirs",
        "https://example.org/r.git",
    )


def test_ctrl_c_stops_the_run_after_the_cleanup() -> None:
    """On a terminal of its own: the command gets Ctrl-C as well, and is waited for."""
    script = (
        "import signal\nfrom pkgkiln import system\n"
        # Ignored where the tests run in the background of a shell, which their processes inherit
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        "command = ['sh', '-c', 'trap \"sleep 0.3; echo cleaned up; exit 255\" INT; echo ready; "
        "sleep 20 & wait']\n"
        "try:\n    print('code', system.stoppable(command))\n"
        "except KeyboardInterrupt:\n    print('stopped')\n"
    )
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", script])
    output = b""
    # Linux ends a terminal nothing has open any more with an error
    with contextlib.suppress(OSError):
        while data := os.read(terminal, 1024):
            output += data
            if b"ready" in data:
                os.write(terminal, b"\x03")
    os.close(terminal)
    os.waitpid(pid, 0)
    # The terminal echoes the key as ^C
    assert output.replace(b"^C", b"").split() == [b"ready", b"cleaned", b"up", b"stopped"]
    assert system.stoppable(["sh", "-c", "exit 3"]) == 3
