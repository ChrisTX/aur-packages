"""Resolving the dependencies of packages to build (docs/design/library.md, step 4).

A dependency (to run or to build: depends, makedepends, checkdepends) is satisfied by the system's
sync repositories as pacman.conf lists them, through pyalpm (libalpm, as pacman resolves it), apart
from the local ones (a file:// server: our own repositories, built from the registries); otherwise by
a package of the registries, by name or by what it provides in a version that satisfies, which is
then built first. The result is the packages to build in order, by pkgbase, and what nothing
satisfies.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pkgkiln import syncdb
from pkgkiln.registries import Candidate, Registries, bare

if TYPE_CHECKING:
    from pkgkiln.unneeded import Entry

CONSTRAINT = re.compile(r"^(?P<name>[^<>=]+)(?P<op><=|>=|<|>|=)(?P<version>.+)$")

# What satisfies a dependency on the system: its repository and package ("extra/glibc"), or None
SystemSatisfier = Callable[[str], str | None]


def vercmp(a: str, b: str) -> int:
    """pacman's comparison of versions (libalpm's, through pyalpm)."""
    import pyalpm  # here: only the resolver needs libalpm

    return int(pyalpm.vercmp(a, b))


def satisfies(version: str, dependency: str) -> bool:
    """Whether a version satisfies a dependency's constraint (none: any version)."""
    match = CONSTRAINT.match(dependency.split(": ", 1)[0])
    if not match:
        return True
    order = vercmp(version, match["version"])
    return {"<": order < 0, "<=": order <= 0, "=": order == 0, ">=": order >= 0, ">": order > 0}[match["op"]]


def provided_version(provide: str) -> str:
    """The version a provides entry gives (libsplit=1: 1), empty without one."""
    return provide.partition("=")[2]


def candidate_satisfies(candidate: Candidate | Entry, dependency: str) -> bool:
    """Whether a package, a registry's or the repository's, satisfies a dependency: by its name and
    version, or by what it provides (a provides without a version only satisfies an unversioned
    dependency), as pacman takes it."""
    name = bare(dependency)
    if candidate.name == name and satisfies(candidate.version, dependency):
        return True
    for provide in candidate.provides:
        if bare(provide) != name:
            continue
        version = provided_version(provide)
        if (version and satisfies(version, dependency)) or not CONSTRAINT.match(dependency.split(": ", 1)[0]):
            return True
    return False


def local_repositories() -> set[str]:
    """The sync repositories of pacman.conf with a file:// server: our own, built from registries."""
    names = subprocess.run(["pacman-conf", "--repo-list"], capture_output=True, text=True, check=True).stdout
    local = set()
    for name in names.split():
        servers = subprocess.run(
            ["pacman-conf", "--repo", name, "Server"], capture_output=True, text=True, check=False
        ).stdout.split()
        if servers and all(server.startswith("file://") for server in servers):
            local.add(name)
    return local


def system_satisfier(dbpath: Path | None = None) -> SystemSatisfier:
    """What satisfies a dependency on this system: the first of pacman.conf's sync repositories,
    our local ones apart, with a package that satisfies it, through pyalpm; as the system's databases
    have them, or those of another DBPath (syncdb.refresh)."""
    import pyalpm  # here: only the resolver needs libalpm

    handle = pyalpm.Handle("/", str(dbpath or syncdb.host()))
    local = local_repositories()
    names = subprocess.run(
        ["pacman-conf", "--repo-list"], capture_output=True, text=True, check=True
    ).stdout.split()
    databases = [handle.register_syncdb(name, 0) for name in names if name not in local]

    def satisfier(dependency: str) -> str | None:
        for database in databases:
            if (
                package := pyalpm.find_satisfier(database.pkgcache, dependency.split(": ", 1)[0])
            ) is not None:
                return f"{database.name}/{package.name}"
        return None

    return satisfier


@dataclass
class Need:
    """Why a package is in a plan: the package that needs it, by which dependency, and what for (to
    run, build or test that one)."""

    by: str
    dependency: str
    purpose: str


@dataclass
class Plan:
    """The packages to build (by pkgbase, each after what it needs), what the system satisfies, and
    what nothing does, with who needs it; and why each package that isn't a target is there."""

    order: list[str] = field(default_factory=list)
    packages: dict[str, Candidate] = field(default_factory=dict)
    system: dict[str, str] = field(default_factory=dict)
    missing: dict[str, list[str]] = field(default_factory=dict)
    needed: dict[str, Need] = field(default_factory=dict)

    def why(self, base: str) -> str:
        """What needs a pkgbase, up to a target, the nearest first: needed to build downloader
        (sdk-9.0), to run kit. Empty for a target."""
        # The first of its packages the plan came across, the closest to a target
        name = next((c.name for c in self.packages.values() if c.base == base), "")
        steps: list[str] = []
        while need := self.needed.get(name):
            # The dependency's name where the package's doesn't tell: provided, or of a split package
            other = bare(need.dependency)
            alias = f" ({other})" if not steps and other != base else ""
            steps.append(f"to {need.purpose} {need.by}{alias}")
            name = need.by
        return f"needed {', '.join(steps)}" if steps else ""

    def bases(self) -> dict[str, list[Candidate]]:
        """The packages of each pkgbase."""
        found: dict[str, list[Candidate]] = {}
        for candidate in self.packages.values():
            found.setdefault(candidate.base, []).append(candidate)
        return found


def resolve(
    targets: Sequence[str],
    registries: Registries,
    system: SystemSatisfier,
    checkdepends: bool = True,
    repository: Collection[str] = (),
    current: Callable[[Candidate], bool] = lambda candidate: False,
) -> Plan:
    """The plan to build targets (names of packages of the registries) with what they need; a
    provider the target repository has (repository: its packages' names) comes before the package
    named like a dependency, as pacman's rules have it. A dependency that is current there needn't be
    built, so only what it needs to run is followed, not what its build would take."""
    plan = Plan()

    def needs(candidate: Candidate) -> tuple[str, ...]:
        if candidate.name not in targets and current(candidate):
            return tuple(candidate.depends)
        checks = candidate.checkdepends if checkdepends else ()
        return (*candidate.depends, *candidate.makedepends, *checks)

    unknown = [name for name in targets if name not in registries.lookup(targets)]
    for name in unknown:
        plan.missing.setdefault(name, []).append("(target)")
    wanted = [name for name in targets if name not in unknown]
    while wanted:
        found = registries.lookup([name for name in wanted if name not in plan.packages])
        level: list[str] = []
        for name in wanted:
            candidate = plan.packages.get(name) or found.get(name)
            if candidate is None or name in plan.packages:
                continue
            plan.packages[name] = candidate
            level += [dependency for dependency in needs(candidate) if dependency]
        wanted = []
        for dependency in dict.fromkeys(level):
            needer = next(c.name for c in plan.packages.values() if dependency in needs(c))
            chosen = choose(dependency, plan, registries, system, repository)
            if chosen is None:
                plan.missing.setdefault(dependency, []).append(needer)
            elif chosen.startswith("system:"):
                plan.system[dependency] = chosen.removeprefix("system:")
            elif chosen not in plan.packages:
                wanted.append(chosen)
                needed_by = plan.packages[needer]
                purpose = (
                    "run"
                    if dependency in needed_by.depends
                    else "build"
                    if dependency in needed_by.makedepends
                    else "test"
                )
                plan.needed.setdefault(chosen, Need(needer, dependency, purpose))
    plan.order = order_bases(plan, checkdepends)
    return plan


def choose(
    dependency: str,
    plan: Plan,
    registries: Registries,
    system: SystemSatisfier,
    repository: Collection[str] = (),
) -> str | None:
    """What satisfies a dependency: "system:<repo>/<package>", a package's name (planned already or
    to plan), or None. By pacman's rules: a package planned (a target among them); a provider the
    target repository has, where it hasn't the package named like it; that package; the first
    provider."""
    if satisfier := system(dependency):
        return f"system:{satisfier}"
    for candidate in plan.packages.values():
        if candidate_satisfies(candidate, dependency):
            return candidate.name
    name = bare(dependency)
    found = registries.lookup([name]).get(name)
    providers = [
        provider for provider in registries.providers(name) if candidate_satisfies(provider, dependency)
    ]
    if not (found is not None and found.name in repository):
        for provider in providers:
            if provider.name in repository:
                return provider.name
    if found is not None and candidate_satisfies(found, dependency):
        return found.name
    return providers[0].name if providers else None


def order_bases(plan: Plan, checkdepends: bool = True) -> list[str]:
    """The pkgbases in an order to build them, each after the pkgbases it needs (a cycle is broken
    where it closes)."""
    needs: dict[str, set[str]] = {base: set() for base in plan.bases()}
    for candidate in plan.packages.values():
        checks = candidate.checkdepends if checkdepends else ()
        for dependency in (*candidate.depends, *candidate.makedepends, *checks):
            for other in plan.packages.values():
                if other.base != candidate.base and candidate_satisfies(other, dependency):
                    needs[candidate.base].add(other.base)
    order: list[str] = []
    visited: set[str] = set()

    def visit(base: str) -> None:
        if base in visited:
            return
        visited.add(base)
        for dependency in sorted(needs[base]):
            visit(dependency)
        order.append(base)

    for base in sorted(needs):
        visit(base)
    return order


def dependants(name: str, candidates: Iterable[Candidate]) -> list[str]:
    """The packages among candidates that need a package of name, directly (depends --reverse)."""
    return sorted(c.name for c in candidates if any(bare(d) == name for d in c.dependencies))
