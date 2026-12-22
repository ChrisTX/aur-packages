"""The dependencies of a build that only the AUR has: found, fetched, reviewed and put before the
packages that need them, to build like those, in the same chroots and repository."""

import os
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from pkgkiln import approvals, aurweb, build, resolve, review, workcopy
from pkgkiln import system as system_side
from pkgkiln.lookup import fetch
from pkgkiln.registries import Candidate, Registries, bare
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState
from pkgkiln.unneeded import Entry, read_database

Query = Callable[[str, Sequence[str], str | None], list[dict[str, Any]]]


def query_aur(kind: str, names: Sequence[str], by: str | None = None) -> list[dict[str, Any]]:
    """The AUR's packages of names (info), or those a search by a field finds for each (search)."""
    if kind == "info":
        return list(aurweb.info(names).values())
    return [record for name in names for record in aurweb.search(name, by or "name-desc")]


def choose(wanted: Mapping[str, Collection[str]], query: Query = query_aur) -> list[str]:
    """The AUR packages to build for dependencies only the AUR has, by name with their constraints.

    The package of the name, if its version satisfies them; else one that provides the name in a
    version that does, the newest, as pacman would take it: 'xeus>=6' is xeus6 (xeus=6.2.1), not the
    AUR's xeus 5.2.3. A name the AUR has no package of, nor one that satisfies, is left out, e.g.
    one that another package chosen provides (dotnet-runtime-11.0).
    """
    versions = {str(r["Name"]): str(r["Version"]) for r in query("info", sorted(wanted), None)}
    chosen = set()
    for name, wants in sorted(wanted.items()):
        if name in versions and all(build.satisfies(versions[name], c) for c in wants):
            chosen.add(name)
            continue
        if not wants:
            continue
        candidates = [str(r["Name"]) for r in query("search", [name], "provides")]
        best: tuple[str, str] | None = None
        for result in query("info", candidates, None) if candidates else []:
            for provide in result.get("Provides") or []:
                provided, _, version = str(provide).partition("=")
                if provided != name or not version or not all(build.satisfies(version, c) for c in wants):
                    continue
                if best is None or build.newer(version, best[1]):
                    best = (str(result["Name"]), version)
        if best:
            print(
                f">>> {name}{','.join(sorted(wants))}: {best[0]} provides {name}={best[1]}", file=sys.stderr
            )
            chosen.add(best[0])
    return sorted(chosen)


def cyclic(plan: resolve.Plan, checkdepends: bool = True) -> bool:
    """Whether a package of the plan needs one that is only built after it, as their dependencies have
    a cycle."""
    place = {base: index for index, base in enumerate(plan.order)}
    return any(
        place[other.base] > place[candidate.base]
        for candidate in plan.packages.values()
        for dependency in (
            candidate.dependencies if checkdepends else (*candidate.depends, *candidate.makedepends)
        )
        for other in plan.packages.values()
        if resolve.candidate_satisfies(other, dependency)
    )


def plan(
    chosen: Sequence[str],
    registries: Registries,
    satisfier: resolve.SystemSatisfier,
    repository: Collection[str] = (),
) -> tuple[resolve.Plan, bool]:
    """The packages to build for those chosen, in order, and whether their checks run: a cycle that
    checkdepends make (python-celery's on python-pytest-celery, which depends on it) is built without."""
    result = resolve.resolve(chosen, registries, satisfier, repository=repository)
    if not cyclic(result):
        return result, True
    print(">>> The AUR dependencies have a cycle, building them without check()", file=sys.stderr)
    return resolve.resolve(chosen, registries, satisfier, checkdepends=False, repository=repository), False


def approve(
    packages: Mapping[str, Candidate],
    reasons: Mapping[str, str],
    clones: Mapping[str, Path],
    no_review: bool,
) -> dict[str, review.Approval]:
    """An approval for each AUR package to build: that of the system's repository, if it has one of
    the fetched commit, else the person's, asked for now and recorded there."""
    try:
        system = build.SystemRepo.find()
        reviewed = RepoState.load(system.name).reviewed
    except build.BuildError, OSError, subprocess.CalledProcessError:
        # No repository to have approvals: each build asks
        system, reviewed = None, {}
    approved: dict[str, review.Approval] = {}
    items = []
    for base, clone in clones.items():
        candidate = next(c for c in packages.values() if c.base == base)
        item = approvals.pending(candidate, clone, reviewed.get(base), reasons[base])
        if item is None:
            approved[base] = approvals.approved_before(reviewed[base])
        elif no_review:
            for warning in item.warnings:
                print(f"warning: {base}: {warning}", file=sys.stderr)
            approved[base] = review.Approval(item.head)
        else:
            items.append(item)
    if not items:
        return approved
    names = " ".join(item.base for item in items)
    if not review.interactive():
        raise build.BuildError(
            f"pkgkiln: AUR packages to review first, on a terminal (or --no-review): {names}"
        )

    def record(decided: dict[str, review.Approval]) -> None:
        if system is None:
            return
        try:
            approvals.record(system, packages, reviewed, decided)
        except (build.BuildError, OSError, subprocess.CalledProcessError) as error:
            print(f"warning: the approvals weren't recorded, sync will ask again: {error}", file=sys.stderr)

    decided, quit = review.review(items, record=record)
    if quit:
        raise build.BuildError("pkgkiln: quit before building anything")
    if skipped := [item.base for item in items if item.base not in decided]:
        raise build.BuildError(f"pkgkiln: not approved, but needed: {' '.join(skipped)}")
    return {**approved, **decided}


def entries(database: Path) -> dict[str, Entry]:
    return read_database(database) if database.exists() else {}


def prepend(
    checkout: Checkout, settings: build.Build, packages: list[str], names: Sequence[str], repo: Path
) -> tuple[list[Path], set[str]]:
    """Put what the packages need of names, dependencies only the AUR has, before them in the build:
    the AUR's packages, reviewed and checked out, with their own dependencies, also those of this
    repository. The folders of the AUR's, and those of them to build without check()."""
    versioned = build.constraints(checkout, packages)
    there = {str(repo): entries(repo / f"{build.REPO_NAME}.db.tar.gz")}
    if settings.system:
        name, root = settings.system
        there[name] = entries(root / f"{name}.db")

    def present(dependency: str) -> str | None:
        for where, found in there.items():
            for entry in found.values():
                if resolve.candidate_satisfies(entry, dependency):
                    return f"{where}/{entry.name}"
        return None

    def wants(name: str) -> list[str]:
        return [name + constraint for constraint in sorted(versioned.get(name, ()))] or [name]

    wanted = []
    for name in names:
        if all(present(dependency) for dependency in wants(name)):
            print(f">>> {name} is in {str(present(name)).rpartition('/')[0]} already", file=sys.stderr)
        else:
            wanted.append(name)
    if not wanted:
        return [], set()
    try:
        chosen = choose({name: versioned.get(name, set()) for name in wanted})
        # A name that is no package of the AUR has to be provided by one of those chosen
        arch = resolve.system_satisfier()
        ours = [name for folder in packages for name in build.package_names(checkout.root / folder)]
        result, checks = plan(
            chosen,
            Registries.default(checkout),
            lambda dependency: present(dependency) or arch(dependency),
            ours,
        )
    except aurweb.AurError as error:
        raise build.BuildError(f"pkgkiln: {error}") from error
    for name in wanted:
        if not all(
            present(dependency)
            or any(
                resolve.candidate_satisfies(candidate, dependency) for candidate in result.packages.values()
            )
            for dependency in wants(name)
        ):
            raise build.BuildError(
                f"pkgkiln: {name} is neither in the repositories, nor a package of this repository or the "
                "AUR, nor provided by one"
            )
    if result.missing:
        raise build.BuildError(
            "\n".join(
                f"pkgkiln: nothing satisfies {dependency} (needed by {', '.join(needers)})"
                for dependency, needers in sorted(result.missing.items())
            )
        )
    found = {candidate.base: candidate for candidate in result.packages.values()}
    from_aur = [base for base in result.order if found[base].folder is None]
    needers = {
        bare(need): Path(folder).name
        for folder in packages
        for need in build.build_needs(checkout.root / folder)
    }
    reasons = {}
    for base in from_aur:
        provided = {name for c in result.packages.values() if c.base == base
                    for name in (c.name, *map(bare, c.provides))}  # fmt: skip
        needer = next((needers[name] for name in sorted(provided) if name in needers), "")
        reasons[base] = result.why(base) or (f"needed by {needer}" if needer else "")
    if settings.dry_run:
        for base in from_aur:
            print(f"# {base} {found[base].version} from the AUR, {reasons[base]}, reviewed and built first")
        return [], set()
    if system_side.running_as_build_user():
        # Nobody to ask: for a repository that belongs to root, sync builds it, with its review
        raise build.BuildError(
            f"{', '.join(from_aur)}: only in the AUR, pkgkiln sync {' '.join(from_aur)} builds it, with its review"
        )
    mirror = os.environ.get("AUR_FETCH_USE_MIRROR", "0") not in ("", "0")
    clones = {base: fetch(base, mirror) for base in from_aur}
    approved = approve(result.packages, reasons, clones, settings.no_review)
    for base, clone in clones.items():
        workcopy.checkout(clone, approved[base].commit, approved[base].patch, build_user=False)
    first = [
        str(clones[base]) if folder is None else str(folder.relative_to(checkout.root))
        for base in result.order
        for folder in (found[base].folder,)
    ]
    packages[:] = [*first, *(package for package in packages if package not in first)]
    return list(clones.values()), set() if checks else {str(clone) for clone in clones.values()}
