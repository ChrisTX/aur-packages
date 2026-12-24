"""Which package upgrades are behind a service that needs a restart: the programs and libraries it has
loaded that were replaced or removed since, the packages those are from, and what pacman's log says
became of these since the service started. Also the time its own package was upgraded, for what a
service has read without keeping it loaded, like the jars of a Java service or the modules of a
Python one."""

from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pkgkiln.build import auth

PROC = Path("/proc")
UPGRADE = re.compile(r"\[([^]]+)\] \[ALPM\] (upgraded|downgraded|reinstalled|installed) (\S+) \((.+)\)")


@dataclass(frozen=True)
class Cause:
    """A package that changed under a service, from the version it started with to the present one;
    without versions, a file that no package has any more. One that's unchanged is the package of a
    failed service, with its installed version."""

    package: str
    old: str = ""
    new: str = ""
    unchanged: bool = False

    def rebuild(self) -> bool:
        """Whether it's still the same upstream version, packaged again: all the versions tell, as Arch adds patches with a new pkgrel, too."""
        return bool(self.old) and self.old.rpartition("-")[0] == self.new.rpartition("-")[0]

    def versions(self) -> tuple[str, str]:
        """What to show as the old and the new version: without the pkgrel, unless only that changed."""
        if self.unchanged:
            return self.old, "unchanged"
        if self.old and self.old == self.new:
            return self.old, "reinstalled"
        if not self.old or self.rebuild():
            return self.old, self.new
        old, new = (version.rpartition("-")[0] for version in (self.old, self.new))
        return old, new


def service_of(cgroup: str) -> str | None:
    """The system's service a process belongs to, by its /proc/PID/cgroup: none for those of a login
    session and of containers, whose files aren't this system's."""
    parts = cgroup.strip().rpartition("::")[2].strip("/").split("/")
    if "machine.slice" in parts or any(p == "payload" or p.startswith("libpod-payload") for p in parts):
        return None
    for number, part in enumerate(parts):
        if part.endswith(".service"):
            if parts[0] == "user.slice" and parts[number + 1 :] != ["init.scope"]:
                return None
            # systemd escapes a name in the cgroup file system that would clash with a file of it
            return part.removeprefix("_")
    return None


def replaced_maps(text: str) -> dict[str, set[str]]:
    """The replaced programs and libraries each process has loaded, by grep's lines of the maps files."""
    found: dict[str, set[str]] = defaultdict(set)
    for line in text.splitlines():
        maps, _, mapping = line.partition(":")
        fields = mapping.split(None, 5)
        if len(fields) == 6 and "x" in fields[1] and fields[5].startswith(("/usr/", "/opt/")):
            found[maps.split("/")[-2]].add(fields[5].removesuffix(" (deleted)"))
    return found


def replaced_files() -> dict[str, set[str]] | None:
    """The replaced programs and libraries of each running service, None if they can't be read."""
    # As root, who may read every process's; grep's own exit code says little, as processes come and go
    script = f"grep -sHF ' (deleted)' {PROC}/[0-9]*/maps; true"
    result = subprocess.run([*auth(), "sh", "-c", script], stdout=subprocess.PIPE, check=False)
    if result.returncode:
        return None
    services: dict[str, set[str]] = defaultdict(set)
    for pid, files in replaced_maps(result.stdout.decode(errors="surrogateescape")).items():
        try:
            service = service_of((PROC / pid / "cgroup").read_text())
        except OSError:
            continue
        if service:
            services[service] |= files
    return services


def library(path: str) -> str:
    """A library's path without its version: libfoo.so.1.2 as libfoo.so."""
    return re.sub(r"\.so\.[\d.]+$", ".so", path)


def numberless(path: str) -> str:
    """A library's path without any numbers: libfoo-262.3-1.so, libpython3.14.so.1.0."""
    folder, _, name = path.rpartition("/")
    return f"{folder}/{re.sub(r'[0-9]+(?:[.][0-9]+)*', '#', library(name))}"


def owners(paths: Collection[str], database: Path) -> dict[str, str]:
    """The package of each path, by pacman's local database. A library whose version is in its name is
    gone after an upgrade: the package that has it in another version now, if only one does."""
    exact: dict[str, str] = {}
    alike: dict[str, set[str]] = defaultdict(set)
    wanted = {path.lstrip("/") for path in paths}
    libraries = {path for path in wanted if ".so" in path}
    folders = {path.rpartition("/")[0] for path in libraries}
    names = {library(path) for path in libraries} | {numberless(path) for path in libraries}
    for files in database.glob("local/*/files"):
        owner = files.parent.name.rsplit("-", 2)[0]
        lines = files.read_text().splitlines()
        exact.update(dict.fromkeys(wanted.intersection(lines), owner))
        for line in lines if names else ():
            if ".so" in line and line.rpartition("/")[0] in folders:
                for name in {library(line), numberless(line)} & names:
                    alike[name].add(owner)
    found = {}
    for path in wanted:
        package: str | None = exact.get(path)
        for name in (library(path), numberless(path)) if path in libraries else ():
            packages = alike.get(name, set())
            if package is None and len(packages) == 1:
                package = next(iter(packages))
        if package:
            found["/" + path] = package
    return found


Changes = dict[str, list[tuple[float, str, str]]]


def changes(log: Iterable[str]) -> Changes:
    """What pacman's log says became of each package: when, and from which version to which."""
    found: Changes = defaultdict(list)
    for line in log:
        if match := UPGRADE.match(line):
            try:
                when = datetime.fromisoformat(match[1]).timestamp()
            except ValueError:
                continue
            old, _, new = match[4].rpartition(" -> ")
            # Reinstalled: the same version; installed: none before
            found[match[3]].append((when, old or (new if match[2] == "reinstalled" else ""), new))
    return found


def cause(package: str, started: float | None, log: Mapping[str, list[tuple[float, str, str]]]) -> Cause:
    """What became of a package since a service started, over all its upgrades since; the last one if
    it isn't known when that was."""
    entries = log.get(package, [])
    since = [entry for entry in entries if started is not None and entry[0] >= started] or entries[-1:]
    return Cause(package, since[0][1], since[-1][2]) if since else Cause(package)


def dropped_by(
    path: str, started: float | None, log: Mapping[str, list[tuple[float, str, str]]], behind: Collection[str]
) -> str | None:
    """The package that no longer has a library in any version (libboost_container.so.1.92.0): the one
    upgraded from the library's version since the service started, where several were (boost and
    boost-libs) the one already behind the service; None if that doesn't settle it."""
    version = re.search(r"\.so\.(\d+(?:\.\d+)+)$", path)
    if not version or started is None:
        return None
    found = {
        package
        for package, entries in log.items()
        for when, old, _ in entries
        if when >= started and old.rpartition("-")[0].rpartition(":")[2] == version[1]
    }
    found = found.intersection(behind) or found
    return next(iter(found)) if len(found) == 1 else None


def order(causes: Iterable[Cause], own: str = "") -> list[Cause]:
    """The service's own package first, then new versions, then rebuilds."""
    return sorted(set(causes), key=lambda c: (c.package != own, c.rebuild(), c.package))
