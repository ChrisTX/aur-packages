"""What still runs from before an upgrade: the kernel, whose modules are gone once pacman has replaced
it, and the services with files that were replaced under them. Two checks find those: checkservices of
archlinux-contrib, which sees the programs and libraries a service has loaded, and the time its package
was upgraded, for the rest, like the jars of a Java service or the modules of a Python one."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from pkgkiln import style
from pkgkiln.build import auth

MODULES = Path("/usr/lib/modules")
# Of a container, which runs its host's kernel
CONTAINER = Path("/run/systemd/container")
# Without pacdiff, a reload of systemd, restarts and the failed units: it only reports then
CHECK = ("checkservices", "-P", "-L", "-R", "-F")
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
    """A running service: its unit file, when it started, and whether it may be restarted by hand."""

    name: str
    unit: str
    started: int
    fixed: bool = False


def running_services() -> list[Service]:
    listed = subprocess.run(
        ["systemctl", "list-units", "--type=service", "--state=running", "--plain", "--no-legend", "--full"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = [line.split()[0] for line in listed.splitlines() if line.strip()]
    if not names:
        return []
    properties = "--property=Id,FragmentPath,ActiveEnterTimestamp,RefuseManualStop"
    shown = subprocess.run(
        ["systemctl", "show", "--timestamp=unix", properties, "--", *names],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    services = []
    for block in shown.split("\n\n"):
        found = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        started = found.get("ActiveEnterTimestamp", "").removeprefix("@")
        if found.get("Id") and started.isdecimal():
            fixed = found.get("RefuseManualStop") == "yes"
            services.append(Service(found["Id"], found.get("FragmentPath", ""), int(started), fixed))
    return services


def installed_since(units: Collection[str], database: Path) -> dict[str, int]:
    """When the package of each unit file was installed or last upgraded, from pacman's local
    database; a unit no package has is left out."""
    wanted = {unit.lstrip("/"): unit for unit in units if unit}
    since = {}
    for files in database.glob("local/*/files"):
        owned = wanted.keys() & set(files.read_text().splitlines())
        if owned and (date := re.search(r"%INSTALLDATE%\n(\d+)", (files.parent / "desc").read_text())):
            since.update({wanted[path]: int(date[1]) for path in owned})
    return since


def older_than_their_package(services: Sequence[Service]) -> list[str]:
    """The services that started before the package with their unit file was last upgraded."""
    dbpath = subprocess.run(["pacman-conf", "DBPath"], capture_output=True, text=True, check=True).stdout
    since = installed_since({service.unit for service in services}, Path(dbpath.strip()))
    return [service.name for service in services if service.started < since.get(service.unit, 0)]


def outdated_services() -> list[str] | None:
    """The running services with replaced programs or libraries, None if that can't be checked."""
    result = subprocess.run([*auth(), *CHECK], stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode:
        return None
    found = re.findall(r"(?m)^'(.+\.service)'$", result.stdout)
    return list(dict.fromkeys(found))


def ends_session(service: str, display_manager: str) -> bool:
    return service == display_manager or bool(SESSION.fullmatch(service.removesuffix(".service")))


def display_manager() -> str:
    """The service of the login screen, by the alias each of them has."""
    command = ["systemctl", "show", "--property=Id", "--value", "display-manager.service"]
    return subprocess.run(command, capture_output=True, text=True, check=False).stdout.strip()


def chosen(answer: str, services: Sequence[str]) -> list[str] | None:
    """The services an answer names, as pacman's selection of a group's packages does: numbers, ranges
    (1-3), a for all, and with ^ what to leave out, of all of them if it names nothing else. None if it
    isn't one."""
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
        else:
            return None
        if word.startswith("^"):
            left_out |= numbers
        else:
            picked |= numbers
    if words and all(word.startswith("^") for word in words):
        picked = everything
    return [services[number - 1] for number in sorted(picked - left_out)]


def ask(services: Sequence[str]) -> list[str]:
    """Which of the services to restart: none, unless the person says so."""
    prompt = style.question(
        "Restart",
        {"a": "all", "1 3-5": "those", "^2": "all but those", "Enter": "none"},
        "each is interrupted briefly",
    )
    while True:
        try:
            answer = input(prompt)
        except EOFError:
            print()
            return []
        if (picked := chosen(answer, services)) is not None:
            return picked
        print(
            f"Numbers from 1 to {len(services)}, ranges like 1-3, ^ before those to leave out, a, or nothing"
        )


def run_services(interactive: bool) -> int:
    """List the services to restart, and restart those the person chooses."""
    running = running_services()
    status, loaded = 0, []
    if not shutil.which(CHECK[0]):
        print("With archlinux-contrib installed, this also finds services with replaced libraries")
    elif (checked := outdated_services()) is None:
        print("checkservices failed: services with replaced libraries may be missing here", file=sys.stderr)
        status = 1
    else:
        loaded = checked
    found = sorted({*loaded, *older_than_their_package(running)}, key=str.lower)
    found = [service for service in found if not service.startswith(OWN)]
    manager, fixed = display_manager(), {service.name for service in running if service.fixed}
    session = [service for service in found if service in fixed or ends_session(service, manager)]
    services = [service for service in found if service not in session]
    if session:
        print(f"Until you restart the computer, these keep their old files: {' '.join(session)}")
    if not services:
        print("No other service needs a restart" if session else "No service needs a restart")
        return status
    count = len(services)
    print(f"{count} service{' still runs' if count == 1 else 's still run'} on files from before an upgrade:")
    width = len(str(count))
    for number, service in enumerate(services, 1):
        print(f"  {style.paint(f'{number:>{width}}', style.KEY)} {service.removesuffix('.service')}")
    picked = ask(services) if interactive else []
    if not picked:
        return status
    if subprocess.run([*auth(), "systemctl", "restart", "--", *picked], check=False).returncode:
        print("Not all of them started again: systemctl --failed lists those", file=sys.stderr)
        return 1
    print(f"Restarted: {' '.join(service.removesuffix('.service') for service in picked)}")
    return status


def run_check(interactive: bool) -> int:
    """What is left to do after an upgrade."""
    if kernel := replaced_kernel():
        warning = "Restart the computer when it suits you"
        print(f"{style.paint(warning, style.WARNING)}: the running kernel, {kernel}, has been replaced")
    return run_services(interactive)
