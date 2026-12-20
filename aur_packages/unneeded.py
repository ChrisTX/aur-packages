"""The packages of the system's aurutils repository that nothing needs any more.

A package is needed if it's installed, if a needed package depends on it to run or to build
(depends, makedepends, checkdepends, by name or by what it provides), or if a needed package of
the same pkgbase is: a split package's others and its debug package, which every build of it adds
again. What's left, e.g. the dependencies of an uninstalled package and their debug packages, can
go.
"""

import re
import subprocess
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from aur_packages.build import CONSTRAINT, SystemRepo, satisfies

DEPENDENCIES = ("DEPENDS", "MAKEDEPENDS", "CHECKDEPENDS")


@dataclass
class Entry:
    """A package of a repository's database, from its desc."""

    name: str
    base: str
    version: str
    desc: str = ""
    filename: str = ""
    # When it was built (seconds since the epoch), 0 if the desc has none
    builddate: int = 0
    provides: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)

    @property
    def debug(self) -> bool:
        """A debug package makepkg split off: named after its pkgbase, with makepkg's description. Not
        a package that is only called like one, e.g. java-debug, whose pkgbase is java-debug."""
        return self.name == f"{self.base}-debug" and self.desc.startswith("Detached debugging symbols for ")


def parse_desc(text: str) -> Entry:
    """A desc of a repository's database: %SECTION% lines, each followed by its values."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if match := re.fullmatch(r"%([A-Z0-9]+)%", line):
            current = sections.setdefault(match[1], [])
        elif line and current is not None:
            current.append(line)
    name = sections["NAME"][0]
    return Entry(
        name=name,
        base=(sections.get("BASE") or [name])[0],
        version=sections["VERSION"][0],
        desc=(sections.get("DESC") or [""])[0],
        filename=(sections.get("FILENAME") or [""])[0],
        builddate=int((sections.get("BUILDDATE") or ["0"])[0]),
        provides=sections.get("PROVIDES", []),
        dependencies=[d for key in DEPENDENCIES for d in sections.get(key, [])],
    )


def read_database(database: Path) -> dict[str, Entry]:
    """The packages of a repository's database, by name."""
    entries = {}
    with tarfile.open(database) as archive:
        for member in archive:
            content = archive.extractfile(member) if member.name.endswith("/desc") else None
            if content:
                entry = parse_desc(content.read().decode())
                entries[entry.name] = entry
    return entries


def satisfiers(dependency: str, entries: dict[str, Entry]) -> list[str]:
    """The packages of the repository that satisfy a dependency: the one of its name, else those that
    provide it in a version that satisfies it (a provides without a version only an unversioned one)."""
    match = CONSTRAINT.match(dependency)
    name, wanted = (match["name"], match["op"] + match["version"]) if match else (dependency, "")
    if name in entries:
        return [name]
    found = []
    for entry in entries.values():
        for provided in entry.provides:
            provided_name, _, provided_version = provided.partition("=")
            if provided_name != name:
                continue
            if not wanted or (provided_version and satisfies(provided_version, wanted)):
                found.append(entry.name)
                break
    return found


def unneeded(entries: dict[str, Entry], installed: set[str]) -> list[str]:
    """The packages of the repository nothing needs: neither installed, nor a dependency of a needed
    package (to run or to build), nor of the pkgbase of a needed package that isn't a debug package
    (an installed debug package keeps only itself, not its pkgbase)."""
    by_base: dict[str, list[str]] = {}
    for name, entry in entries.items():
        by_base.setdefault(entry.base, []).append(name)
    needed: set[str] = set()
    queue = [name for name in entries if name in installed]
    while queue:
        name = queue.pop()
        if name in needed:
            continue
        needed.add(name)
        entry = entries[name]
        queue += [d for dependency in entry.dependencies for d in satisfiers(dependency, entries)]
        if not entry.debug:
            queue += by_base[entry.base]
    return sorted(set(entries) - needed)


def installed_packages() -> set[str]:
    """The names of the installed packages."""
    result = subprocess.run(["pacman", "-Qq"], capture_output=True, text=True, check=True)
    return set(result.stdout.split())


def run_unneeded(remove: bool) -> int:
    """List the packages of the aurutils repository nothing needs, and with remove, remove them."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    names = unneeded(entries, installed_packages())
    if not names:
        print(f"Every package of {system.name} is needed", file=sys.stderr)
        return 0
    for name in names:
        entry = entries[name]
        print(f"{name} {entry.version}" + (" (debug package)" if entry.debug else ""))
    if not remove:
        print(f"aur-packages unneeded --remove removes them from {system.name}", file=sys.stderr)
        return 0
    signed = system.signed()
    system.check(signed)
    command = ["repo-remove", "--wait-for-lock", "--remove", *(["--sign"] if signed else [])]
    subprocess.run([*command, "--", str(system.db), *names], cwd=system.root, check=True)
    # Whatever repo-remove -R leaves of them, e.g. their signatures, and only theirs
    for name in names:
        filename = entries[name].filename
        for path in (system.root / filename, system.root / f"{filename}.sig") if filename else ():
            path.unlink(missing_ok=True)
    print(
        f"Removed {len(names)} packages from {system.name}, pacman -Syu syncs its database", file=sys.stderr
    )
    return 0
