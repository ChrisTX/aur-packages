"""Reinstall what a rebuild changed without a new version: installed packages whose package in the
system's aurutils repository has the same version but a newer build date, as a rebuild (build
--dependants --add, a VCS package's) leaves them. pacman only upgrades to a newer version, so it
keeps the old builds otherwise.

pacman -Syu with them as targets reinstalls them, as it reinstalls every target it's given at the
same version, and upgrades the rest with them, so the system never has a partial upgrade.
"""

import os
import subprocess
import sys
from pathlib import Path

from pkgkiln import style
from pkgkiln.build import SystemRepo, auth
from pkgkiln.unneeded import Entry, parse_desc, read_database


def installed_entries() -> dict[str, Entry]:
    """The installed packages, from pacman's local database, by name."""
    dbpath = subprocess.run(["pacman-conf", "DBPath"], capture_output=True, text=True, check=True).stdout
    entries = {}
    for desc in Path(dbpath.strip(), "local").glob("*/desc"):
        entry = parse_desc(desc.read_text())
        entries[entry.name] = entry
    return entries


def rebuilt(repo: dict[str, Entry], installed: dict[str, Entry]) -> list[str]:
    """The installed packages the repository has a newer build of, at the same version."""
    return sorted(
        name
        for name, entry in installed.items()
        if (built := repo.get(name)) and built.version == entry.version and built.builddate > entry.builddate
    )


def run_reinstall(dry_run: bool, upgrade: bool = False) -> int:
    """Reinstall the installed packages that the aurutils repository has a newer build of; with
    upgrade, upgrade the system also when there are none."""
    system = SystemRepo.find()
    names = rebuilt(read_database(system.db), installed_entries())
    if not names and not upgrade:
        print(f"The installed packages of {system.name} are its builds", file=sys.stderr)
        return 0
    command = [*auth(), "pacman", "-Syu", *(f"{system.name}/{name}" for name in names)]
    if not dry_run and sys.stderr.isatty():
        # It usually follows sync, in the same window
        print(style.heading("Upgrading the system with pacman", sys.stderr), file=sys.stderr)
    if names:
        print(f"Rebuilt in {system.name} since they were installed: {' '.join(names)}", file=sys.stderr)
    if dry_run:
        print(" ".join(command))
        return 0
    sys.stderr.flush()
    os.execvp(command[0], command)
