"""pkgkiln up, and what it says is left to do."""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pkgkiln import reinstall, restart, up

REPORT = """:: Services with broken maps files
Found: 5
-------8<-------------------------------8<---------
'cups.service'
'gdm.service'
'getty@tty1.service'
'pkgkiln-prepare@ours.service'
'nginx.service'
-------8<-------------------------------8<---------
:: Services missing on the system bus
Found: 1
-------8<-------------------------------8<---------
'cups.service'
-------8<-------------------------------8<---------
"""


# keycloak is only found by its package, nginx by both
OLDER = ["auditd.service", "keycloak.service", "nginx.service"]


def test_older_than_their_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, date, files in (
        ("keycloak-2-1", 200, "%FILES%\nusr/\nusr/lib/systemd/system/keycloak.service\n"),
        ("memcached-1-1", 100, "%FILES%\nusr/lib/systemd/system/memcached@.service\n"),
    ):
        folder = tmp_path / "local" / name
        folder.mkdir(parents=True)
        (folder / "files").write_text(files)
        (folder / "desc").write_text(f"%NAME%\nx\n\n%BUILDDATE%\n999\n\n%INSTALLDATE%\n{date}\n")
    units = "/usr/lib/systemd/system"
    services = [
        restart.Service("keycloak.service", f"{units}/keycloak.service", 150),
        restart.Service("memcached@sogo.service", f"{units}/memcached@.service", 150),
        restart.Service("own.service", "/etc/systemd/system/own.service", 1),
    ]
    answer = subprocess.CompletedProcess([], 0, f"{tmp_path}/\n")
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: answer)
    assert restart.older_than_their_package(services) == ["keycloak.service"]
    # Restarted by a hook of its own after the upgrade
    services[0].started = 201
    assert restart.older_than_their_package(services) == []


def test_replaced_kernel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restart, "MODULES", tmp_path)
    monkeypatch.setattr(restart, "CONTAINER", tmp_path / "container")
    assert restart.replaced_kernel("7.1-zen") == ""  # no kernel installed at all
    (tmp_path / "7.2-zen").mkdir()
    (tmp_path / "7.2-zen" / "vmlinuz").touch()
    assert restart.replaced_kernel("7.2-zen") == ""
    # Modules of its own, e.g. from DKMS, can stay behind
    (tmp_path / "7.1-zen").mkdir()
    assert restart.replaced_kernel("7.1-zen") == "7.1-zen"
    (tmp_path / "container").touch()
    assert restart.replaced_kernel("7.1-zen") == ""


def test_chosen() -> None:
    services = ["w", "x", "y", "z"]
    assert restart.chosen("", services) == []
    assert restart.chosen(" a ", services) == services
    assert restart.chosen("3, 1 3", services) == ["w", "y"]
    assert restart.chosen("2-3 4", services) == ["x", "y", "z"]
    # Without the ones named: of all, or of those picked
    assert restart.chosen("^2", services) == restart.chosen("a ^2", services) == ["w", "y", "z"]
    assert restart.chosen("1-3 ^2-3", services) == ["w"]
    for wrong in ("0", "5", "3-5", "3-2", "1 x", "-1", "y", "^", "^9", "1-"):
        assert restart.chosen(wrong, services) is None


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The commands run_services runs, with the report above."""
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        output = REPORT if "checkservices" in command else "gdm.service\n" if "show" in command else ""
        return subprocess.CompletedProcess(command, 0, output)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(restart, "running_services", lambda: [restart.Service("auditd.service", "", 0, True)])
    monkeypatch.setattr(restart, "older_than_their_package", lambda services: OLDER)
    monkeypatch.setattr(restart, "auth", lambda: ["root"])

    def restarted(services: list[str]) -> bool:
        commands.append(["restart", *services])
        return True

    monkeypatch.setattr(restart, "restart", restarted)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    return commands


def test_only_chosen_services_restart(
    ran: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def restarted(*answers: str) -> list[str]:
        ran.clear()
        left = list(answers)
        monkeypatch.setattr("builtins.input", lambda prompt: left.pop(0))
        assert restart.run_services(interactive=bool(answers)) == 0 and not left
        return [service for command in ran if command[0] == "restart" for service in command[1:]]

    assert restarted("") == []
    out = capsys.readouterr().out
    # Those that end the session are named, not offered; the unattended build isn't either
    assert "their old files: auditd.service gdm.service getty@tty1.service\n" in out
    assert "3 services still run on" in out and "2 keycloak\n" in out and out.count("nginx") == 1
    assert "prepare" not in out
    assert restarted("9", "2") == ["keycloak.service"]
    assert restarted("a") == ["cups.service", "keycloak.service", "nginx.service"]
    # Without someone to ask, only the list
    assert restarted() == []
    # Without archlinux-contrib, those its package tells about are left
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert restarted("a") == ["keycloak.service", "nginx.service"]


def test_restart_says_which_are_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With a systemctl whose restart takes a while: quick is through before slow, broken fails."""
    fake = tmp_path / "systemctl"
    fake.write_text(f"""#!/bin/sh
cd {tmp_path} || exit
if [ "$1" = restart ]; then
  touch jobs; sleep 0.5; touch quick; sleep 1; touch slow broken; rm jobs; exit 1
fi
shift 3
for service; do
  name=${{service%.service}}
  echo "Id=$service"
  if [ -e "$name" ]; then
    echo InvocationID=2
    [ "$name" = broken ] && echo ActiveState=failed || echo ActiveState=active
  else
    echo InvocationID=1; echo ActiveState=active
    [ -e jobs ] && echo Job=7
  fi
  echo
done
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(restart, "auth", list)
    assert not restart.restart(["broken.service", "quick.service", "slow.service"])
    assert [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()] == [
        ["quick", "restarted"],
        ["broken", "didn't start again"],
        ["slow", "restarted"],
    ]
    # A command that fails before systemd has the jobs, at the password
    for name in ("quick", "slow", "broken"):
        (tmp_path / name).unlink()
    monkeypatch.setattr(restart, "auth", lambda: ["false"])
    assert not restart.restart(["quick.service"])
    assert capsys.readouterr().out.split(maxsplit=1) == ["quick", "not restarted\n"]
    monkeypatch.setenv("COLUMNS", "40")
    assert restart.waiting_line(["a.service"], 3.2) == "  waiting for a (3 s)"
    long = restart.waiting_line(["a-long-name.service"] * 9, 12)
    assert len(long) < 40 and long.endswith("… (12 s)")


def test_the_steps(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    steps: list[str] = []
    results = {"sync": 0, "pacman": 0}
    repository = {"ours": Path("/srv")}

    def step(name: str) -> int:
        steps.append(name)
        return results.get(name, 0)

    monkeypatch.setattr(up, "local_repositories", lambda: repository)
    monkeypatch.setattr(reinstall, "names_to_reinstall", lambda: ["ours/tool"])
    monkeypatch.setattr(up, "finish", lambda command: step(command[1]))
    monkeypatch.setattr(up, "auth", lambda: ["root"])
    monkeypatch.setattr(restart, "run_check", lambda interactive: step("check"))
    answers = [""]
    monkeypatch.setattr("builtins.input", lambda prompt: answers[0])

    monkeypatch.setattr(reinstall, "targets_for", lambda names: [f"ours/{name}" for name in names])

    def run(
        interactive: bool = True, dry_run: bool = False, check: bool = False, *names: str
    ) -> tuple[int, list[str]]:
        steps.clear()
        return up.run_up(lambda: step("sync"), interactive, dry_run, check, names), list(steps)

    assert run() == (0, ["sync", "pacman", "check"])
    assert run(check=True) == (0, ["check"])
    capsys.readouterr()
    assert run(dry_run=True) == (0, ["sync"])
    assert "root pacman -Syu ours/tool" in capsys.readouterr().out
    # Those named are installed as well, once each
    assert run(True, True, False, "devtools", "tool") == (0, ["sync"])
    assert "root pacman -Syu ours/tool ours/devtools\n" in capsys.readouterr().out
    # sync failed: only if the person says so, and never after Ctrl-C
    results["sync"] = 1
    assert run() == run(interactive=False) == (1, ["sync"])
    answers[0] = "y"
    assert run() == (0, ["sync", "pacman", "check"])
    results["sync"] = up.INTERRUPTED
    assert run() == (up.INTERRUPTED, ["sync"])
    # pacman declined or failed
    results.update(sync=0, pacman=1)
    assert run() == (1, ["sync", "pacman"])
    # A machine that only installs
    repository.clear()
    results["pacman"] = 0
    assert run() == (0, ["pacman", "check"])
    capsys.readouterr()
    assert run(True, True, False, "packages/overrides/devtools") == (0, [])
    assert "root pacman -Syu devtools\n" in capsys.readouterr().out


def test_ctrl_c_lets_pacman_finish(tmp_path: Path) -> None:
    """The signal goes to both, as a terminal sends it: pacman cleans up for a while, and up waits."""
    done = tmp_path / "done"
    pacman = f"trap 'sleep 1; echo > {done}; exit 3' INT; echo > {done}.ready; while :; do sleep 0.05; done"
    # A background job ignores the signal, and what it starts does as well: undone first
    code = (
        "import signal, sys; from pkgkiln import up; "
        "signal.signal(signal.SIGINT, signal.default_int_handler); "
        f"sys.exit(up.finish(['sh', '-c', {pacman!r}]))"
    )
    root = Path(up.__file__).parents[1]
    with subprocess.Popen([sys.executable, "-c", code], cwd=root, start_new_session=True) as process:
        deadline = time.monotonic() + 20
        while not Path(f"{done}.ready").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGINT)
        try:
            assert process.wait(timeout=20) == 3
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            raise
    assert done.exists()
