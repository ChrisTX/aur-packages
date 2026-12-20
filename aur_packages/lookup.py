"""Looking packages up in the registries: info, depends and fetch (docs/design/library.md, step 4).

info shows a package from wherever it resolves, depends the plan to build packages (resolve), and
fetch keeps the AUR's git repositories of packages in $XDG_DATA_HOME/pkgkiln/aur/<pkgbase>, which
stay for the diffs a review shows; a clone there is fetched, not merged, so nothing changes before a
review. With AUR_FETCH_USE_MIRROR=1, from the AUR's mirror on GitHub, a branch per pkgbase, as
aurutils' aur fetch.
"""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from aur_packages import aurweb, resolve
from aur_packages.registries import Candidate, Registries
from aur_packages.repo import Checkout

MIRROR = "https://github.com/archlinux/aur.git"


def clones_dir() -> Path:
    """Where the AUR's clones are kept: for good, the reviews diff against them."""
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "pkgkiln" / "aur"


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
        print("aur-packages info: expected packages", file=sys.stderr)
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
        print("aur-packages depends: expected packages", file=sys.stderr)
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


def fetch(base: str, mirror: bool) -> Path:
    """The AUR's git repository of a pkgbase in clones_dir(): cloned, or fetched if it's there."""
    target = clones_dir() / base
    if (target / ".git").is_dir():
        subprocess.run(["git", "-C", str(target), "fetch", "--quiet", "origin"], check=True)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    if mirror:
        command = ["git", "clone", "--quiet", "--single-branch", "--branch", base, MIRROR, str(target)]
    else:
        command = ["git", "clone", "--quiet", f"{aurweb.location()}/{base}.git", str(target)]
    subprocess.run(command, check=True)
    return target


def run_fetch(checkout: Checkout, names: Sequence[str]) -> int:
    """Fetch the AUR's repositories of packages; those of a local registry are where they are."""
    if not names:
        print("aur-packages fetch: expected packages", file=sys.stderr)
        return 2
    chain = Registries.default(checkout)
    found = chain.lookup(names)
    mirror = os.environ.get("AUR_FETCH_USE_MIRROR", "0") not in ("", "0")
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
                print(fetch(candidate.base, mirror))
            except subprocess.CalledProcessError as error:
                print(f"{name}: git failed: {error}", file=sys.stderr)
                status = 1
    return status
