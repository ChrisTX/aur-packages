"""What still runs from before an upgrade: the kernel, whose modules are gone once pacman has replaced
it, and the services with files that were replaced under them (checkservices of archlinux-contrib)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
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
    r"(user|getty|serial-getty|container-getty|autovt)@.*|display-manager|dbus(-broker)?|systemd-logind"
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


def outdated_services() -> list[str] | None:
    """The running services with files from before an upgrade, None if that can't be checked."""
    result = subprocess.run([*auth(), *CHECK], stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode:
        return None
    found = re.findall(r"(?m)^'(.+\.service)'$", result.stdout)
    return [service for service in dict.fromkeys(found) if not service.startswith(OWN)]


def ends_session(service: str, display_manager: str) -> bool:
    return service == display_manager or bool(SESSION.fullmatch(service.removesuffix(".service")))


def display_manager() -> str:
    """The service of the login screen, by the alias each of them has."""
    command = ["systemctl", "show", "--property=Id", "--value", "display-manager.service"]
    return subprocess.run(command, capture_output=True, text=True, check=False).stdout.strip()


def chosen(answer: str, services: Sequence[str]) -> list[str] | None:
    """The services an answer names, by their numbers or a for all; None if it isn't one."""
    words = answer.replace(",", " ").split()
    if words in (["a"], ["all"]):
        return list(services)
    if not all(word.isdecimal() and 1 <= int(word) <= len(services) for word in words):
        return None
    return [services[number - 1] for number in sorted({int(word) for word in words})]


def ask(services: Sequence[str]) -> list[str]:
    """Which of the services to restart: none, unless the person says so."""
    prompt = style.question(
        "Restart", {"a": "all", "1 2 …": "those", "Enter": "none"}, "each is interrupted briefly"
    )
    while True:
        try:
            answer = input(prompt)
        except EOFError:
            print()
            return []
        if (picked := chosen(answer, services)) is not None:
            return picked
        print(f"Numbers from 1 to {len(services)}, a, or nothing")


def run_services(interactive: bool) -> int:
    """List the services to restart, and restart those the person chooses."""
    if not shutil.which(CHECK[0]):
        print("With archlinux-contrib installed, this also lists the services to restart")
        return 0
    found = outdated_services()
    if found is None:
        print("The services to restart couldn't be checked", file=sys.stderr)
        return 1
    manager = display_manager()
    session = [service for service in found if ends_session(service, manager)]
    services = [service for service in found if service not in session]
    if session:
        print(f"Until you restart the computer, these keep their old files: {' '.join(session)}")
    if not services:
        print("No other service needs a restart" if session else "No service needs a restart")
        return 0
    count = len(services)
    print(f"{count} service{' still runs' if count == 1 else 's still run'} on files from before an upgrade:")
    width = len(str(count))
    for number, service in enumerate(services, 1):
        print(f"  {style.paint(f'{number:>{width}}', style.KEY)} {service.removesuffix('.service')}")
    picked = ask(services) if interactive else []
    if not picked:
        return 0
    if subprocess.run([*auth(), "systemctl", "restart", "--", *picked], check=False).returncode:
        print("Not all of them started again: systemctl --failed lists those", file=sys.stderr)
        return 1
    print(f"Restarted: {' '.join(service.removesuffix('.service') for service in picked)}")
    return 0


def run_check(interactive: bool) -> int:
    """What is left to do after an upgrade."""
    if kernel := replaced_kernel():
        warning = "Restart the computer when it suits you"
        print(f"{style.paint(warning, style.WARNING)}: the running kernel, {kernel}, has been replaced")
    return run_services(interactive)
