"""One run at a time on a repository, and on a chroot's root."""

import fcntl
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from pkgkiln import build, chroot, cli, commit, locks, system
from pkgkiln.repostate import RepoState, state_dir

HOLD = "import fcntl, os, sys; f = os.open(sys.argv[2], os.O_RDONLY); fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()"


@contextmanager
def another_run(path: Path) -> Iterator[subprocess.Popen[str]]:
    """Another process that holds the lock until its input ends, called like pkgkiln."""
    command = [sys.executable, "-c", HOLD, "/usr/bin/pkgkiln", str(path)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout and process.stdout.readline() == "held\n"
        yield process


def free(path: Path) -> bool:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)
    return True


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    found = build.SystemRepo("ours", tmp_path, tmp_path / "ours.db")
    monkeypatch.setattr(build.SystemRepo, "find", lambda: found)
    folder = state_dir("ours")
    folder.mkdir(parents=True)
    return folder


def test_says_who_holds_it(tmp_path: Path) -> None:
    with another_run(tmp_path) as process:
        assert locks.holder(tmp_path).startswith(f"pkgkiln {tmp_path} (process {process.pid}, since ")
        busy = pytest.raises(locks.Busy, match=f"using it: pkgkiln .*process {process.pid}")
        with busy, locks.held(tmp_path, "it", wait=False):
            pass
        # Killed, it leaves no lock behind
        process.kill()
        process.wait()
        assert free(tmp_path) and not locks.holder(tmp_path)


def test_waits_for_the_other_run(repository: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with another_run(repository) as process:
        started = time.monotonic()
        # It ends in a moment
        killer = subprocess.Popen(["sh", "-c", f"sleep 0.3; kill {process.pid}"])
        assert cli.alone(lambda: 7 if not free(repository) else 1) == 7
        assert time.monotonic() - started >= 0.25
        killer.wait()
    assert "Waiting until it's done" in capsys.readouterr().err
    assert free(repository)


def test_plans_and_the_preparation_do_not_wait(repository: Path) -> None:
    ran: list[str] = []

    def run() -> int:
        ran.append("run")
        return 0

    with another_run(repository):
        assert cli.alone(run, plan_only=True) == 1
        assert cli.alone(run, unattended=True) == 0
    assert not ran
    assert cli.alone(run, plan_only=True) == 0 and ran


def test_errors_free_the_lock(repository: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def run() -> int:
        raise build.BuildError("broken", 3)

    assert cli.alone(run) == 3
    assert "broken" in capsys.readouterr().err and free(repository)


def test_chroot_is_updated_under_devtools_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conf = tmp_path / "conf"
    conf.touch()
    container = chroot.Chroot(tmp_path / "x86_64", conf, conf)
    lock = Path(f"{container.root}.lock")
    held: dict[str, bool] = {}

    def run(command: list[str], *_: object) -> int:
        if "mkarchroot" in command:
            lock.parent.mkdir(exist_ok=True)
            lock.touch()  # by mkarchroot, which takes it itself
        held[command[1]] = lock.exists() and not free(lock)
        return 0

    monkeypatch.setattr(system, "stoppable", run)
    container.prepare()
    assert held == {"install": False, "mkarchroot": False, "arch-nspawn": True}
    assert free(lock)


def test_commit_reads_the_state_under_the_lock(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A change that waited for another one keeps what that one recorded."""

    @contextmanager
    def after_another(_: build.SystemRepo) -> Iterator[None]:
        state = RepoState.load("ours")
        state.reviewed["theirs"] = {"commit": "a"}
        state.save()
        yield

    monkeypatch.setattr(build.SystemRepo, "locked", after_another)
    commit.apply(commit.Change("ours", reviewed={"mine": {"commit": "b"}}), build.SystemRepo.find())
    assert set(RepoState.load("ours").reviewed) == {"theirs", "mine"}
