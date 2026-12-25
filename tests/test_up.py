"""pkgkiln up, and what it says is left to do."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest

from pkgkiln import causes, reinstall, restart, style, up

Cause = causes.Cause
OPENSSL = Cause("openssl", "3.6.1-1", "3.6.2-1")
# What outdated finds; an unattended build isn't one to restart
BEHIND = {
    "auditd.service": [Cause("systemd-libs", "262.3-1", "263-1")],
    "cups.service": [OPENSSL],
    "gdm.service": [OPENSSL],
    "getty@tty1.service": [OPENSSL],
    "keycloak.service": [Cause("keycloak", "26.8.3-1", "26.8.4-1")],
    "chronyd.service": [Cause("nettle", "3.10.2-1", "3.10.2-2")],
    "pkgkiln-prepare@ours.service": [OPENSSL],
}


def test_causes() -> None:
    assert not OPENSSL.rebuild()
    rebuilt = Cause("nettle", "1:3-1", "1:3-2")
    assert rebuilt.versions() == ("1:3-1", "1:3-2") and rebuilt.rebuild()
    assert OPENSSL.versions() == ("3.6.1", "3.6.2")
    assert Cause("own", "1-1", "1-1").versions() == ("1-1", "reinstalled")
    assert Cause("libgone.so.1").versions() == ("", "") and Cause("new", "", "1-1").versions() == ("", "1-1")
    log = causes.changes(
        [
            "[2026-12-01T10:00:00+0100] [ALPM] upgraded openssl (3.6.0-1 -> 3.6.1-1)\n",
            "[2026-12-02T10:00:00+0100] [ALPM] upgraded openssl (3.6.1-1 -> 3.6.1-2)\n",
            "[2026-12-03T10:00:00+0100] [ALPM] upgraded openssl (3.6.1-2 -> 3.6.2-1)\n",
            "[2026-12-03T10:00:01+0100] [ALPM] reinstalled own (1-1)\n",
            "[2026-12-03T10:00:02+0100] [PACMAN] Running 'pacman -Syu'\n",
        ]
    )
    # From the version it started with to the present one, over all upgrades since
    between = datetime.fromisoformat("2026-12-01T12:00:00+01:00").timestamp()
    assert causes.cause("openssl", between, log) == OPENSSL
    assert causes.cause("openssl", None, log) == Cause("openssl", "3.6.1-2", "3.6.2-1")
    assert causes.cause("own", between, log) == Cause("own", "1-1", "1-1")
    assert causes.cause("unknown", between, log) == Cause("unknown")
    own = Cause("z", "1-1", "2-1")
    assert causes.order([rebuilt, OPENSSL, own, OPENSSL], "z") == [own, OPENSSL, rebuilt]


def test_service_of() -> None:
    assert causes.service_of("0::/system.slice/cups.service\n") == "cups.service"
    nested = "0::/system.slice/system-getty.slice/getty@tty1.service"
    assert causes.service_of(nested) == "getty@tty1.service"
    user = "0::/user.slice/user-1000.slice/user@1000.service"
    assert causes.service_of(f"{user}/init.scope") == "user@1000.service"
    # A person's programs, a login session and containers, whose files are others
    for other in (
        f"{user}/app.slice/firefox.service",
        "0::/user.slice/user-1000.slice/session-2.scope",
        "0::/machine.slice/systemd-nspawn@x.service/payload",
        "0::/system.slice/office.service/libpod-payload-1a2b",
        "0::/init.scope",
    ):
        assert causes.service_of(other) is None


def test_replaced_maps() -> None:
    text = """\
/proc/8/maps:7f00-7f01 r-xp 00000000 00:1b 123                        /usr/lib/libfoo.so.1.2 (deleted)
/proc/8/maps:7f01-7f02 r--p 00000000 00:1b 123                        /usr/lib/libdata.so.1 (deleted)
/proc/8/maps:7f02-7f03 r-xs 00000000 00:1b 123                        /memfd:jit (deleted)
/proc/9/maps:7f00-7f01 r-xp 00000000 00:1b 123                        /usr/lib/a b (deleted)
"""
    assert causes.replaced_maps(text) == {"8": {"/usr/lib/libfoo.so.1.2"}, "9": {"/usr/lib/a b"}}


def local_package(root: Path, name: str, version: str, date: int, *files: str) -> None:
    folder = root / "local" / f"{name}-{version}"
    folder.mkdir(parents=True)
    (folder / "files").write_text("%FILES%\n" + "\n".join(files) + "\n")
    (folder / "desc").write_text(f"%NAME%\n{name}\n\n%BUILDDATE%\n999\n\n%INSTALLDATE%\n{date}\n")


def test_outdated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    units = "usr/lib/systemd/system"
    local_package(tmp_path, "keycloak", "2-1", 200, "usr/", f"{units}/keycloak.service")
    local_package(tmp_path, "memcached", "1-1", 100, f"{units}/memcached@.service", "usr/bin/memcached")
    # Libraries whose version is in their name, now in another one, and two that differ in a number
    local_package(tmp_path, "nghttp2", "2-1", 200, "usr/lib/libnghttp2.so.14.31.0")
    local_package(tmp_path, "nghttp3", "1-1", 100, "usr/lib/libnghttp3.so.9.1.0")
    local_package(tmp_path, "systemd", "263-1", 200, "usr/lib/systemd/libsystemd-shared-263-1.so")
    stamp = "[1970-01-01T00:03:20+0000] [ALPM] upgraded"
    log = tmp_path / "pacman.log"
    log.write_text("".join(f"{stamp} {name} (1-1 -> 2-1)\n" for name in ("keycloak", "nghttp2", "systemd")))
    monkeypatch.setattr(restart, "pacman_path", lambda setting: log if setting == "LogFile" else tmp_path)
    services = [
        restart.Service("keycloak.service", f"/{units}/keycloak.service", 150),
        restart.Service("memcached@sogo.service", f"/{units}/memcached@.service", 150),
        restart.Service("own.service", "/etc/systemd/system/own.service", 150),
    ]
    keycloak = Cause("keycloak", "1-1", "2-1")
    assert restart.outdated(services, {}) == {"keycloak.service": [keycloak]}
    libraries = [
        "/usr/lib/libnghttp2.so.14.30.0",
        "/usr/lib/systemd/libsystemd-shared-262.3-1.so",
        "/usr/lib/libgone.so.1",
    ]
    assert restart.outdated(services, {"own.service": libraries})["own.service"] == [
        Cause("libgone.so.1"),
        Cause("nghttp2", "1-1", "2-1"),
        Cause("systemd", "1-1", "2-1"),
    ]
    # Restarted by a hook of its own after the upgrade
    services[0].started = 201
    assert restart.outdated(services, {}) == {}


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
    assert restart.chosen("x 4", services) == ["x", "z"]
    for wrong in ("0", "5", "3-5", "3-2", "1 q", "-1", "yes", "^", "^9", "1-"):
        assert restart.chosen(wrong, services) is None


@pytest.fixture
def restarts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The services run_services restarts, of those above."""
    services: list[str] = []

    def restarted(picked: list[str]) -> bool:
        services.extend(picked)
        return True

    monkeypatch.setattr(restart, "restart", restarted)
    monkeypatch.setattr(restart, "running_services", lambda: [restart.Service("auditd.service", "", 0, True)])
    monkeypatch.setattr(restart, "failed_services", list)
    monkeypatch.setattr(restart, "display_manager", lambda: "gdm.service")
    monkeypatch.setattr(restart, "outdated", lambda services, replaced: BEHIND)
    monkeypatch.setattr(causes, "replaced_files", dict)
    return services


def test_only_chosen_services_restart(
    restarts: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def restarted(*answers: str) -> list[str]:
        restarts.clear()
        left = list(answers)
        monkeypatch.setattr("builtins.input", lambda prompt: left.pop(0))
        assert restart.run_services(interactive=bool(answers)) == 0 and not left
        return list(restarts)

    assert restarted("") == []
    # Those that end the session are named, not offered; the unattended build isn't either
    assert (
        capsys.readouterr().out
        == """\
Until you restart the computer, these keep their old files:
┌────────────┬──────────────┬───────┬───────┐
│ Service    │ Package      │ Old   │ New   │
├────────────┼──────────────┼───────┼───────┤
│ auditd     │ systemd-libs │ 262.3 │ 263   │
├────────────┼──────────────┼───────┼───────┤
│ gdm        │ openssl      │ 3.6.1 │ 3.6.2 │
├────────────┼──────────────┼───────┼───────┤
│ getty@tty1 │ openssl      │ 3.6.1 │ 3.6.2 │
└────────────┴──────────────┴───────┴───────┘

2 services still run on files from before a new version:
┌───┬──────────┬──────────┬────────┬────────┐
│ # │ Service  │ Package  │ Old    │ New    │
├───┼──────────┼──────────┼────────┼────────┤
│ 1 │ cups     │ openssl  │ 3.6.1  │ 3.6.2  │
├───┼──────────┼──────────┼────────┼────────┤
│ 2 │ keycloak │ keycloak │ 26.8.3 │ 26.8.4 │
└───┴──────────┴──────────┴────────┴────────┘

1 service still runs on files from before a new package release of the same version:
┌───┬─────────┬─────────┬──────────┬──────────┐
│ # │ Service │ Package │ Old      │ New      │
├───┼─────────┼─────────┼──────────┼──────────┤
│ 3 │ chronyd │ nettle  │ 3.10.2-1 │ 3.10.2-2 │
└───┴─────────┴─────────┴──────────┴──────────┘

"""
    )
    assert restarted("9", "2") == ["keycloak.service"]
    assert restarted("a") == ["cups.service", "keycloak.service", "chronyd.service"]
    # By the package behind them; one behind none that can be restarted isn't an answer
    assert restarted("openssl") == ["cups.service"]
    assert restarted("systemd-libs", "^nettle") == ["cups.service", "keycloak.service"]
    # Without someone to ask, only the list
    assert restarted() == []
    # Without root's look at the libraries, what is known is still listed
    monkeypatch.setattr(causes, "replaced_files", lambda: None)
    assert restart.run_services(interactive=False) == 1
    assert "may be missing here" in capsys.readouterr().err


def test_a_library_its_package_dropped() -> None:
    log = {
        "boost": [(5.0, "1.92.0-2", "1.93.0-1")],
        "boost-libs": [(5.0, "1.92.0-2", "1.93.0-1")],
        "epoch": [(5.0, "1:4.2-1", "1:4.3-1")],
    }
    gone = "/usr/lib/libboost_container.so.1.92.0"
    assert causes.dropped_by(gone, 1.0, log, {"boost-libs", "znc"}) == "boost-libs"
    assert causes.dropped_by("/usr/lib/libe.so.4.2", 1.0, log, set()) == "epoch"
    # Two it could be, upgraded before the service started, or a version that says too little
    assert causes.dropped_by(gone, 1.0, log, {"znc"}) is None
    assert causes.dropped_by(gone, 9.0, log, {"boost-libs"}) is None
    assert causes.dropped_by("/usr/lib/libe.so.4", 1.0, log, set()) is None


def test_failed_services_are_offered(
    restarts: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ("thelounge", "own", "apparmor", "pkgkiln-prepare@o")
    failed = [restart.Service(f"{name}.service", f"/{name}", 0) for name in names]
    fixed = {"thelounge.service": [Cause("thelounge", "4.5.2-1", "4.5.2-1.1")]}
    monkeypatch.setattr(restart, "failed_services", lambda: failed)
    monkeypatch.setattr(restart, "outdated", lambda services, replaced: fixed if services == failed else {})
    monkeypatch.setattr(
        restart, "installed_since", lambda units, database: {"/apparmor": ("apparmor", "5-2", 0)}
    )
    monkeypatch.setattr("builtins.input", lambda prompt: "thelounge")
    assert restart.run_services(interactive=True) == 0
    assert (
        capsys.readouterr().out
        == """\
3 services failed, with what became of the packages since:
┌───┬───────────┬──────────────┬─────────┬───────────┐
│ # │ Service   │ Package      │ Old     │ New       │
├───┼───────────┼──────────────┼─────────┼───────────┤
│ 1 │ apparmor  │ apparmor     │ 5-2     │ unchanged │
├───┼───────────┼──────────────┼─────────┼───────────┤
│ 2 │ own       │ no package's │         │           │
├───┼───────────┼──────────────┼─────────┼───────────┤
│ 3 │ thelounge │ thelounge    │ 4.5.2-1 │ 4.5.2-1.1 │
└───┴───────────┴──────────────┴─────────┴───────────┘

"""
    )
    assert restarts == ["thelounge.service"]


def test_new_versions_stand_out(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(
        style, "paint", lambda text, code, stream=None: f"<{text}>" if code == style.GOOD else text
    )
    behind = [
        Cause("wpa", "2:2.12-1", "2:2.12.2-1"),
        Cause("libb2", "0.98-3", "0.98-4"),
        Cause("zlib", "1-1", "1-1"),
    ]
    restart.listed(["a.service"], {"a.service": behind})
    shown = capsys.readouterr().out
    assert "<2:2.12.2   >" in shown and shown.count("<") == 1


def test_failed_jobs_are_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    shown = "".join(
        f"Type={kind}\nRemainAfterExit={remains}\nId={name}.service\nFragmentPath=/u/{name}.service\nStateChangeTimestamp=@5\n\n"
        for name, kind, remains in (
            ("web", "simple", "no"),
            ("backup", "oneshot", "no"),
            ("apparmor", "oneshot", "yes"),
        )
    )

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        listed = "web.service loaded failed failed Web\nbackup.service loaded failed failed Backup\n"
        return subprocess.CompletedProcess(command, 0, shown if "show" in command else listed)

    monkeypatch.setattr(subprocess, "run", run)
    assert restart.failed_services() == [
        restart.Service(f"{name}.service", f"/u/{name}.service", 5) for name in ("web", "apparmor")
    ]


def test_a_narrow_terminal_wraps_the_table(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "60")
    many = [Cause("a-package-with-a-rather-long-name", "1.0-1", "1.1-1"), Cause("short", "1-1", "1-2")]
    restart.listed(["a-service.service"], {"a-service.service": many}, 1)
    lines = capsys.readouterr().out.splitlines()
    # One service: a line for each package, the long name over two, and none between them
    assert len(lines) == 7 and {len(line) for line in lines} == {60}
    assert lines[3].startswith("│ 1 │ a-service │ a-package-with-a-") and lines[5].startswith(
        "│   │           │ short "
    )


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


def test_restart_in_raw_mode(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    """sudo's raw mode doesn't return to the first column at a new line: the lines do it themselves."""
    runs = iter(
        [{"a.service": "1", "b.service": "1"}, {"a.service": "2", "b.service": "1"}, {"b.service": "2"}]
    )

    def progress(_services: Sequence[str]) -> dict[str, dict[str, str]]:
        return {name: {"ActiveState": "active", "InvocationID": run} for name, run in next(runs).items()}

    monkeypatch.setattr(restart, "progress", progress)
    monkeypatch.setattr(restart, "auth", lambda: ["sh", "-c", "sleep 0.45", "sh"])
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert restart.restart(["a.service", "b.service"])
    out = capfd.readouterr().out
    assert out.count("restarted") == 2
    assert "waiting for b" in out
    assert "\n" not in out.replace("\r\n", "")
