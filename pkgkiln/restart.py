"""What still runs from before an upgrade: the kernel, whose modules are gone once pacman has replaced
it, and the services with files that were replaced under them, with the package upgrades behind each
(causes.py)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pkgkiln import causes, style
from pkgkiln.build import auth
from pkgkiln.causes import Cause

MODULES = Path("/usr/lib/modules")
# Of a container, which runs its host's kernel
CONTAINER = Path("/run/systemd/container")
# Without pacdiff, a reload of systemd, restarts and the failed units: it only reports then
# Restarting these ends the session of the person who asks, or the system's
SESSION = re.compile(
    r"(user|getty|serial-getty|container-getty|autovt|kmsconvt)@.*|display-manager|dbus(-broker)?|systemd-logind"
)
# A build that runs unattended isn't one to restart
OWN = "pkgkiln-prepare@"


def replaced_kernel(running: str = "") -> str:
    """The running kernel, if an upgrade has replaced it: it can't load modules any more, e.g. for a
    USB stick, until the computer restarts. Empty if it's still installed, or no kernel is."""
    running = running or os.uname().release
    if CONTAINER.exists() or not any(MODULES.glob("*/vmlinuz")) or (MODULES / running / "vmlinuz").exists():
        return ""
    return running


@dataclass
class Service:
    """A running service: its unit file, when it started, and whether it may be restarted by hand; or
    a failed one, with when it failed."""

    name: str
    unit: str
    started: int
    fixed: bool = False


def services_in(state: str, since: str) -> list[Service]:
    """The services in a state of systemd's, and when they got there by one of their timestamps."""
    listed = subprocess.run(
        ["systemctl", "list-units", "--type=service", f"--state={state}", "--plain", "--no-legend", "--full"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = [line.split()[0] for line in listed.splitlines() if line.strip()]
    if not names:
        return []
    properties = f"--property=Id,FragmentPath,{since},RefuseManualStop,Type,RemainAfterExit"
    shown = subprocess.run(
        ["systemctl", "show", "--timestamp=unix", properties, "--", *names],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    services = []
    for block in shown.split("\n\n"):
        found = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        started = found.get(since, "").removeprefix("@")
        if state == "failed" and found.get("Type") == "oneshot" and found.get("RemainAfterExit") != "yes":
            # A job, such as a backup: for its timer or its caller to run again. One that remains, like
            # apparmor.service, is a state of the system that's missing
            continue
        if found.get("Id") and started.isdecimal():
            fixed = found.get("RefuseManualStop") == "yes"
            services.append(Service(found["Id"], found.get("FragmentPath", ""), int(started), fixed))
    return services


def running_services() -> list[Service]:
    return services_in("running", "ActiveEnterTimestamp")


def failed_services() -> list[Service]:
    """The services that failed, which an upgrade may have fixed: they don't run, so nothing else
    here would find them."""
    return services_in("failed", "StateChangeTimestamp")


def installed_since(units: Collection[str], database: Path) -> dict[str, tuple[str, str, int]]:
    """The package of each unit file, its version and when it was installed or last upgraded, from pacman's local
    database; a unit no package has is left out."""
    wanted = {unit.lstrip("/"): unit for unit in units if unit}
    since = {}
    for files in database.glob("local/*/files"):
        owned = wanted.keys() & set(files.read_text().splitlines())
        if owned and (date := re.search(r"%INSTALLDATE%\n(\d+)", (files.parent / "desc").read_text())):
            package, *version = files.parent.name.rsplit("-", 2)
            since.update({wanted[path]: (package, "-".join(version), int(date[1])) for path in owned})
    return since


def pacman_path(setting: str) -> Path:
    """A path of pacman's configuration."""
    result = subprocess.run(["pacman-conf", setting], capture_output=True, text=True, check=True)
    return Path(result.stdout.strip())


def outdated(services: Sequence[Service], replaced: Mapping[str, Collection[str]]) -> dict[str, list[Cause]]:
    """The services that run on files from before an upgrade, with the upgrades: those with replaced
    programs or libraries, and those that started before the package with their unit file was last
    upgraded."""
    database = pacman_path("DBPath")
    packages = installed_since({service.unit for service in services}, database)
    owners = causes.owners({path for paths in replaced.values() for path in paths}, database)
    with pacman_path("LogFile").open(errors="replace") as lines:
        log = causes.changes(lines)
    known = {service.name: service for service in services}
    found = {}
    for name in {*known, *replaced}:
        service = known.get(name)
        started = service.started if service else None
        own, _, upgraded = packages.get(service.unit if service else "", ("", "", 0))
        behind = {causes.cause(own, started, log)} if started is not None and started < upgraded else set()
        paths = replaced.get(name, ())
        behind |= {causes.cause(owners[path], started, log) for path in paths if path in owners}
        packages_behind = {cause.package for cause in behind}
        for path in paths:
            if path not in owners:
                package = causes.dropped_by(path, started, log, packages_behind)
                behind.add(causes.cause(package, started, log) if package else Cause(Path(path).name))
        if behind:
            found[name] = causes.order(behind, own)
    return found


def since_failure(services: Sequence[Service]) -> dict[str, list[Cause]]:
    """What became of the packages of failed services since: their upgrades, or that there were none.
    Nothing for a service whose unit file no package has."""
    changed = outdated(services, {})
    packages = installed_since({service.unit for service in services}, pacman_path("DBPath"))
    unchanged = {
        service.name: [Cause(package, version, version, unchanged=True)]
        for service in services
        if service.name not in changed
        for package, version, _ in [packages.get(service.unit, ("", "", 0))]
        if package
    }
    return {service.name: [] for service in services} | unchanged | changed


def ends_session(service: str, display_manager: str) -> bool:
    return service == display_manager or bool(SESSION.fullmatch(service.removesuffix(".service")))


def display_manager() -> str:
    """The service of the login screen, by the alias each of them has."""
    command = ["systemctl", "show", "--property=Id", "--value", "display-manager.service"]
    return subprocess.run(command, capture_output=True, text=True, check=False).stdout.strip()


def chosen(
    answer: str, services: Sequence[str], behind: Mapping[str, Sequence[Cause]] | None = None
) -> list[str] | None:
    """The services an answer names, as pacman's selection of a group's packages does: numbers, ranges
    (1-3), a for all, and with ^ what to leave out, of all of them if it names nothing else; also a
    package, for the services it's behind, or a service. None if it isn't one."""
    named_by: dict[str, set[int]] = {}
    for number, service in enumerate(services, 1):
        for name in {service.removesuffix(".service"), *(c.package for c in (behind or {}).get(service, ()))}:
            named_by.setdefault(name, set()).add(number)
    everything = set(range(1, len(services) + 1))
    words = answer.replace(",", " ").split()
    picked: set[int] = set()
    left_out: set[int] = set()
    for word in words:
        named = word.removeprefix("^")
        if named in ("a", "all"):
            numbers = everything
        elif match := re.fullmatch(r"(\d+)(?:-(\d+))?", named, re.ASCII):
            first, last = int(match[1]), int(match[2] or match[1])
            if not 1 <= first <= last <= len(services):
                return None
            numbers = set(range(first, last + 1))
        elif named in named_by:
            numbers = named_by[named]
        else:
            return None
        if word.startswith("^"):
            left_out |= numbers
        else:
            picked |= numbers
    if words and all(word.startswith("^") for word in words):
        picked = everything
    return [services[number - 1] for number in sorted(picked - left_out)]


def ask(services: Sequence[str], behind: Mapping[str, Sequence[Cause]]) -> list[str]:
    """Which of the services to restart: none, unless the person says so."""
    # As an example of a package to answer with, the one behind most of them
    packages = Counter(
        cause.package
        for service in services
        for cause in behind[service]
        if cause.new and not cause.unchanged
    )
    example = {packages.most_common(1)[0][0]: "those behind it"} if packages else {}
    prompt = style.question(
        "Restart",
        {"a": "all", "1 3-5": "those", "^2": "all but those", **example, "Enter": "none"},
        "each is interrupted briefly",
    )
    while True:
        try:
            answer = input(prompt)
        except EOFError:
            print()
            return []
        if (picked := chosen(answer, services, behind)) is not None:
            return picked
        print(
            f"Numbers from 1 to {len(services)}, ranges like 1-3, a package or service of the list, "
            "^ before those to leave out, a, or nothing"
        )


def progress(services: Sequence[str]) -> dict[str, dict[str, str]]:
    """How far systemd is with each service: its state, the start it's from (InvocationID), and the
    job it still has for it, if any."""
    command = ["systemctl", "show", "--property=Id,ActiveState,InvocationID,Job", "--", *services]
    shown = subprocess.run(command, capture_output=True, text=True, check=False).stdout
    blocks = [dict(line.split("=", 1) for line in b.splitlines() if "=" in line) for b in shown.split("\n\n")]
    # In the order they were asked for: an alias has the Id of another
    return dict(zip(services, blocks, strict=False))


def waiting_line(services: Sequence[str], seconds: float) -> str:
    """What is waited for, in one line of the terminal."""
    names = [service.removesuffix(".service") for service in services]
    end = f" ({seconds:.0f} s)"
    room = shutil.get_terminal_size().columns - len(end) - 1
    text = f"  waiting for {', '.join(names)}"
    return (text if len(text) <= room else text[: room - 1] + "…") + end


def restart(services: Sequence[str]) -> bool:
    """Restart services, saying which are through while the others still stop or start; whether all of
    them run again. One command for all: systemd does them at the same time, in the order they need."""
    before = progress(services)
    left = list(services)
    terminal = sys.stdout.isatty()
    started = time.monotonic()
    began = False
    width = max(len(service.removesuffix(".service")) for service in services)
    # sudo sets the terminal to raw mode while its command runs, where a new line alone doesn't
    # return to the first column
    newline = "\r\n" if terminal else "\n"

    def through(service: str, now: dict[str, str], restarted: bool) -> None:
        if not restarted and now.get("ActiveState") == "active":
            # systemctl failed before it, e.g. as the password was wrong
            word = style.paint("not restarted", style.WARNING)
        elif now.get("ActiveState") == "active":
            word = style.paint("restarted", style.GOOD)
        else:
            word = style.paint("didn't start again", style.WARNING)
        print(f"  {service.removesuffix('.service'):<{width}}  {word}", end=newline, flush=True)
        left.remove(service)

    with subprocess.Popen([*auth(), "systemctl", "restart", "--", *services]) as process:
        while True:
            try:
                code: int | None = process.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                code = None
            now = progress(left)
            again = {
                s for s in left if now.get(s, {}).get("InvocationID") != before.get(s, {}).get("InvocationID")
            }
            # Nothing is said until systemd has the jobs: sudo may still ask for the password
            began = began or bool(again) or any(state.get("Job") for state in now.values())
            if terminal and began:
                print("\r\x1b[K", end="")
            for service in list(left):
                state = now.get(service, {})
                if code is not None or (service in again and not state.get("Job")):
                    through(service, state, service in again)
            if code is not None:
                return code == 0
            if terminal and began and left:
                print(waiting_line(left, time.monotonic() - started), end="", flush=True)


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count != 1 else ''}"


def counted(number: int) -> str:
    return f"{number} service{' still runs' if number == 1 else 's still run'}"


def listed(services: Sequence[str], behind: Mapping[str, Sequence[Cause]], first: int | None = None) -> None:
    """The services with the upgrades behind them, a row for each, numbered from first, if it's given.
    A new version stands out from a new package release of the same one."""

    def row(cause: Cause) -> list[str]:
        old, new = cause.versions()
        return [
            cause.package,
            old,
            style.Styled(new, style.GOOD) if cause.old and not cause.rebuild() else new,
        ]

    groups = []
    for number, service in enumerate(services, first or 0):
        rows = [row(cause) for cause in behind[service]] or [["no package's", "", ""]]
        names = [service.removesuffix(".service"), *[""] * (len(rows) - 1)]
        numbers = [str(number), *[""] * (len(rows) - 1)]
        groups.append(
            [
                [*([shown] if first else []), name, *cells]
                for shown, name, cells in zip(numbers, names, rows, strict=True)
            ]
        )
    header = [*(["#"] if first else []), "Service", "Package", "Old", "New"]
    print(style.table(header, groups, [style.KEY] if first else []))


def run_services(interactive: bool) -> int:
    """List the services to restart, and restart those the person chooses."""
    running = running_services()
    status, replaced = 0, causes.replaced_files()
    if replaced is None:
        print(
            "Services with replaced libraries couldn't be looked for and may be missing here", file=sys.stderr
        )
        status, replaced = 1, {}
    behind = outdated(running, replaced)
    found = sorted((service for service in behind if not service.startswith(OWN)), key=str.lower)
    manager, fixed = display_manager(), {service.name for service in running if service.fixed}
    session = [service for service in found if service in fixed or ends_session(service, manager)]
    rebuilt = [s for s in found if s not in session and all(cause.rebuild() for cause in behind[s])]
    upgraded = [service for service in found if service not in session and service not in rebuilt]
    failing = failed_services()
    failed = sorted((s.name for s in failing if not s.name.startswith(OWN)), key=str.lower)
    behind |= since_failure(failing)
    services = [*failed, *upgraded, *rebuilt]
    if session:
        print("Until you restart the computer, these keep their old files:")
        listed(session, behind)
    if not services:
        print("\nNo other service needs a restart" if session else "No service needs a restart")
        return status
    sections = (
        (failed, f"{plural(len(failed), 'service')} failed, with what became of the packages since:"),
        (upgraded, f"{counted(len(upgraded))} on files from before a new version:"),
        (rebuilt, f"{counted(len(rebuilt))} on files from before a new package release of the same version:"),
    )
    number, before = 1, bool(session)
    for names, title in sections:
        if names:
            print(f"\n{title}" if before else title)
            listed(names, behind, number)
            number, before = number + len(names), True
    print()
    picked = ask(services, behind) if interactive else []
    if not picked:
        return status
    if not restart(picked):
        print("Not all of them started again: systemctl --failed lists those", file=sys.stderr)
        return 1
    return status


def run_check(interactive: bool) -> int:
    """What is left to do after an upgrade."""
    if kernel := replaced_kernel():
        warning = "Restart the computer when it suits you"
        print(f"{style.paint(warning, style.WARNING)}: the running kernel, {kernel}, has been replaced\n")
    return run_services(interactive)
