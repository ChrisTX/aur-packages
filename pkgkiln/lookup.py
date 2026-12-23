"""Looking packages up in the registries: info, depends and fetch (docs/design/library.md, step 4).

info shows a package from wherever it resolves, depends the plan to build packages (resolve), and
fetch keeps the AUR's git repositories of packages in $XDG_DATA_HOME/pkgkiln/aur/<pkgbase>, or for a
repository that belongs to root in the build user's /var/lib/pkgkiln/aur, fetched as it, which stay
for the diffs a review shows; a clone there is fetched, not merged, so nothing changes before a
review. With AUR_FETCH_USE_MIRROR=1, from the AUR's mirror on GitHub, a branch per pkgbase, as
aurutils' aur fetch.
"""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from pkgkiln import aurweb, network, resolve, system
from pkgkiln.registries import Candidate, Registries
from pkgkiln.repo import Checkout

MIRROR = "https://github.com/archlinux/aur.git"


def clones_dir(build_user: bool = False) -> Path:
    """Where the AUR's clones are kept: for good, the reviews diff against them; the build user's
    for a repository that belongs to root."""
    if build_user:
        return system.AUR_CLONES
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "pkgkiln" / "aur"


def for_build_user() -> bool:
    """Whether the system repository belongs to root, whose clones are the build user's."""
    from pkgkiln.build import BuildError, SystemRepo  # here: build imports this module

    try:
        return system.system_repository(SystemRepo.find().name)
    except BuildError, OSError, subprocess.CalledProcessError:
        return False


def describe(candidate: Candidate) -> list[str]:
    """The lines info shows of a package."""
    lines = [
        f"{candidate.registry}/{candidate.name} {candidate.version}",
        f"    {candidate.description}" if candidate.description else "",
        f"    pkgbase: {candidate.base}" if candidate.base != candidate.name else "",
        f"    folder: {candidate.folder}" if candidate.folder else "",
    ]
    for label, values in (
        ("provides", candidate.provides),
        ("depends", candidate.depends),
        ("makedepends", candidate.makedepends),
        ("checkdepends", candidate.checkdepends),
        ("optdepends", candidate.optdepends),
    ):
        if values:
            # optdepends have descriptions with spaces of their own
            lines.append(f"    {label}: {('; ' if label == 'optdepends' else ' ').join(values)}")
    record = candidate.record
    if record:
        maintainer = record.get("Maintainer") or "orphaned"
        lines.append(f"    maintainer: {maintainer}, votes: {record.get('NumVotes', 0)}")
        if record.get("OutOfDate"):
            lines.append("    flagged out of date")
    return [line for line in lines if line]


def run_info(checkout: Checkout, names: Sequence[str]) -> int:
    """Show packages from the registries they resolve to, and which other registry has them too."""
    if not names:
        print("pkgkiln info: expected packages", file=sys.stderr)
        return 2
    chain = Registries.default(checkout)
    status = 0
    for name in names:
        found = [found for registry in chain.registries if (found := registry.lookup([name]).get(name))]
        if not found:
            print(f"{name}: in no registry", file=sys.stderr)
            status = 1
            continue
        print("\n".join(describe(found[0])))
        for other in found[1:]:
            print(f"    shadows {other.registry}/{other.name} {other.version}")
    return status


def run_depends(checkout: Checkout, names: Sequence[str], graph: bool, reverse: bool) -> int:
    """The plan to build packages: the pkgbases in order with their registries, what the system
    satisfies and what nothing does; --graph as DOT, --reverse the local packages that need them."""
    if not names:
        print("pkgkiln depends: expected packages", file=sys.stderr)
        return 2
    chain = Registries.default(checkout)
    if reverse:
        candidates = chain.local_packages()
        for name in names:
            print(f"{name}: {' '.join(resolve.dependants(name, candidates)) or '(nothing)'}")
        return 0
    try:
        plan = resolve.resolve(names, chain, resolve.system_satisfier())
    except aurweb.AurError as error:
        print(error, file=sys.stderr)
        return 1
    bases = plan.bases()
    if graph:
        print("digraph depends {")
        for base, candidates in sorted(bases.items()):
            for candidate in candidates:
                for dependency in candidate.dependencies:
                    for other in plan.packages.values():
                        if other.base != base and resolve.candidate_satisfies(other, dependency):
                            print(f'  "{other.base}" -> "{base}";')
        print("}")
    else:
        for base in plan.order:
            candidate = bases[base][0]
            print(f"{candidate.registry}/{base} {candidate.version}")
        for dependency, satisfier in sorted(plan.system.items()):
            print(f"  {dependency}: {satisfier}", file=sys.stderr)
    for dependency, needers in sorted(plan.missing.items()):
        print(f"Nothing satisfies {dependency} (needed by {', '.join(needers)})", file=sys.stderr)
    return 1 if plan.missing else 0


def fetch(base: str, mirror: bool, build_user: bool = False) -> Path:
    """The AUR's git repository of a pkgbase in clones_dir(): cloned, or fetched if it's there; as the
    build user, in its folder, for a repository that belongs to root."""
    target = clones_dir(build_user) / base
    url = MIRROR if mirror else f"{aurweb.location()}/{base}.git"

    def run(command: list[str]) -> None:
        network.git(system.as_build_user(command) if build_user else command, url)

    if (target / ".git").is_dir():
        run(system.git(target, "fetch", "--quiet", "origin"))
        return target
    if not build_user:
        target.parent.mkdir(parents=True, exist_ok=True)
    if mirror:
        run(["git", "clone", "--quiet", "--single-branch", "--branch", base, url, str(target)])
    else:
        run(["git", "clone", "--quiet", url, str(target)])
    return target


def run_fetch(checkout: Checkout, names: Sequence[str]) -> int:
    """Fetch the AUR's repositories of packages; those of a local registry are where they are."""
    if not names:
        print("pkgkiln fetch: expected packages", file=sys.stderr)
        return 2
    chain = Registries.default(checkout)
    found = chain.lookup(names)
    mirror = os.environ.get("AUR_FETCH_USE_MIRROR", "0") not in ("", "0")
    build_user = for_build_user()
    status = 0
    for name in names:
        candidate = found.get(name)
        if candidate is None:
            print(f"{name}: in no registry", file=sys.stderr)
            status = 1
        elif candidate.folder is not None:
            print(f"{candidate.folder}  ({candidate.registry}, a local registry)")
        else:
            try:
                print(fetch(candidate.base, mirror, build_user))
            except subprocess.CalledProcessError as error:
                print(f"{name}: git failed: {error}", file=sys.stderr)
                status = 1
    return status
