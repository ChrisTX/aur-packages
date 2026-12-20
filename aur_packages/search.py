"""search: everywhere a package can come from, in one list (docs/design/library.md, step 4).

Arch Linux's repositories as pacman.conf lists them (through pyalpm, as pacman -Ss searches them),
our local repositories apart; then the local registries; then the AUR (its RPC). Each result says
where it's from and its version, whether it's installed, whether the system's aurutils repository
has it; a package of ours that the AUR has as well, with the AUR's version and status, and an AUR
package that Arch has as well, with where. A name in Arch's repositories comes first, as pacman
would install it from there.
"""

import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aur_packages import aurweb
from aur_packages.registries import Candidate, LocalRegistry, Registries
from aur_packages.repo import Checkout


@dataclass
class Result:
    """A package a search found."""

    source: str
    name: str
    version: str
    description: str
    notes: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        head = f"{self.source}/{self.name} {self.version}" + "".join(f" [{note}]" for note in self.notes)
        return [head, f"    {self.description}"] if self.description else [head]


def matches(terms: Sequence[str], *texts: str) -> bool:
    """Whether every term (a regular expression, case ignored, as pacman -Ss) matches one of texts."""
    return all(any(re.search(term, text, re.IGNORECASE) for text in texts) for term in terms)


def arch_results(terms: Sequence[str]) -> list[Result]:
    """What Arch Linux's repositories have (pacman.conf's sync repositories, our local ones apart)."""
    import pyalpm  # here: only the searches of the system need libalpm

    from aur_packages.resolve import local_repositories

    dbpath = subprocess.run(
        ["pacman-conf", "DBPath"], capture_output=True, text=True, check=True
    ).stdout.strip()
    handle = pyalpm.Handle("/", dbpath)
    local = local_repositories()
    names = subprocess.run(
        ["pacman-conf", "--repo-list"], capture_output=True, text=True, check=True
    ).stdout.split()
    results = []
    for name in names:
        if name in local:
            continue
        for package in handle.register_syncdb(name, 0).search(*terms):
            results.append(Result(name, package.name, package.version, package.desc or ""))
    return results


def installed_versions() -> dict[str, str]:
    """The installed packages and their versions (pacman's local database, through pyalpm)."""
    import pyalpm

    dbpath = subprocess.run(
        ["pacman-conf", "DBPath"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return {package.name: package.version for package in pyalpm.Handle("/", dbpath).get_localdb().pkgcache}


def repository_packages() -> set[str]:
    """The packages of the system's aurutils repository, none without one."""
    from aur_packages.build import SystemRepo
    from aur_packages.unneeded import read_database

    try:
        return set(read_database(SystemRepo.find().db))
    except Exception:  # noqa: BLE001 (no aurutils, no repository: nothing to mark)
        return set()


def local_results(terms: Sequence[str], chain: Registries) -> list[Candidate]:
    """What the local registries have whose name or description matches."""
    return [
        candidate
        for registry in chain.registries
        if isinstance(registry, LocalRegistry)
        for candidate in sorted(registry.index().values(), key=lambda c: c.name)
        if matches(terms, candidate.name, candidate.description)
    ]


def search(
    terms: Sequence[str],
    chain: Registries,
    by: str = "name-desc",
    arch: Callable[[Sequence[str]], list[Result]] = arch_results,
    installed: Callable[[], dict[str, str]] = installed_versions,
    repository: Callable[[], set[str]] = repository_packages,
) -> list[Result]:
    """The results of a search: Arch's repositories, the local registries, the AUR. The AUR is
    searched by the longest term, as its RPC takes one, and filtered by the others; a search by
    another field than name and description (by) only asks the AUR."""
    by_text = by in ("name", "name-desc")
    arch_found = arch(terms) if by_text else []
    local_found = local_results(terms, chain) if by_text else []
    # The AUR's RPC takes one plain term: the longest, without the characters of a regular expression
    plain = max((re.sub(r"[\\^$.*+?()\[\]{}|]", "", term) for term in terms), key=len)
    aur_found: list[dict[str, Any]] = [
        record
        for record in (aurweb.search(plain, by=by) if len(plain) >= 2 else [])
        if not by_text or matches(terms, record["Name"], record.get("Description") or "")
    ]
    aur_by_name = {record["Name"]: record for record in aur_found}
    # The AUR's records of our packages, also those its search didn't find, for their versions
    ours = {candidate.name for candidate in local_found}
    aur_by_name.update(aurweb.info(ours - set(aur_by_name)) if ours else {})
    in_arch = {result.name: result.source for result in arch_found}
    shadowing = chain.lookup(list(aur_by_name))
    versions, in_repo = installed(), repository()

    def marks(name: str, version: str) -> list[str]:
        notes = []
        if name in versions:
            notes.append("installed" if versions[name] == version else f"installed: {versions[name]}")
        if name in in_repo:
            notes.append("in the aurutils repository")
        return notes

    results = []
    for result in arch_found:
        result.notes = marks(result.name, result.version)
        results.append(result)
    for candidate in local_found:
        notes = []
        if record := aur_by_name.get(candidate.name):
            status = (
                "orphaned"
                if record.get("Maintainer") is None
                else "flagged"
                if record.get("OutOfDate")
                else ""
            )
            notes.append(f"aur: {record['Version']}" + (f", {status}" if status else ""))
        results.append(
            Result(
                candidate.registry,
                candidate.name,
                candidate.version,
                candidate.description,
                notes + marks(candidate.name, candidate.version),
            )
        )
    for name, record in sorted(aur_by_name.items()):
        if name in ours or record not in aur_found:
            continue
        notes = [f"also in {in_arch[name]}"] if name in in_arch else []
        if (shadow := shadowing.get(name)) is not None and shadow.registry != "aur":
            notes.append(f"shadowed by {shadow.registry}/{shadow.name} {shadow.version}")
        if record.get("OutOfDate"):
            notes.append("flagged out of date")
        if record.get("Maintainer") is None:
            notes.append("orphaned")
        results.append(
            Result(
                "aur",
                name,
                record["Version"],
                record.get("Description") or "",
                notes + marks(name, record["Version"]),
            )
        )
    return results


def run_search(checkout: Checkout, terms: Sequence[str], by: str | None) -> int:
    """Search Arch's repositories, the local registries and the AUR."""
    if not terms:
        print("aur-packages search: expected search terms", file=sys.stderr)
        return 2
    try:
        results = search(terms, Registries.default(checkout), by or "name-desc")
    except (aurweb.AurError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    for result in results:
        print("\n".join(result.lines()))
    return 0 if results else 1
