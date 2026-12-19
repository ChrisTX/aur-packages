"""The packages of local/: ours, not published to the AUR, often reworks of the AUR's packages."""

import sys
from collections.abc import Sequence
from typing import Any

from aur_packages import maintainers
from aur_packages.git import clean_ignored, git
from aur_packages.git import run as run_git
from aur_packages.overrides import vercmp
from aur_packages.repo import Checkout, SelectionError
from aur_packages.srcinfo import Srcinfo


def aur_versions(checkout: Checkout, folders: Sequence[str]) -> dict[str, str]:
    """The AUR's versions of the packages of local/, by pkgbase, of those the AUR has."""
    srcinfos = [Srcinfo.load(checkout.root / folder) for folder in folders]
    found: dict[str, dict[str, Any]] = (
        maintainers.aur_info([srcinfo.pkgnames()[0] for srcinfo in srcinfos]) if srcinfos else {}
    )
    return {base: str(package["Version"]) for base, package in found.items()}


def local_status(checkout: Checkout, folder: str, theirs: str | None) -> int:
    """Print how a package of local/ compares with the AUR's package (theirs, its version).

    0 while it's needed, 1 once the AUR has caught up, 2 if the AUR doesn't have the package.
    """
    srcinfo = Srcinfo.load(checkout.root / folder)
    name, ours = srcinfo.pkgbase, srcinfo.version()
    if theirs is None:
        print(f"{name:<30} {ours}, not on the AUR")
        return 2
    if vercmp(theirs, ours) >= 0:
        print(f"{name:<30} {ours}, the AUR has {theirs}: the package of local/ can go")
        return 1
    print(f"{name:<30} {ours}, the AUR has {theirs}")
    return 0


def local_of(checkout: Checkout, packages: Sequence[str]) -> list[str]:
    selected = checkout.select(packages)
    for folder in selected:
        if not folder.startswith("local/"):
            raise SelectionError(f"Not a package of local/: {folder}")
    return selected


def run_check(checkout: Checkout, packages: Sequence[str]) -> int:
    """Compare the packages of local/ with the AUR, failing if the AUR has caught up with one."""
    folders = (
        local_of(checkout, packages)
        if packages
        else [f for f in checkout.package_dirs() if f.startswith("local/")]
    )
    theirs = aur_versions(checkout, folders)
    statuses = [
        local_status(checkout, f, theirs.get(Srcinfo.load(checkout.root / f).pkgbase)) for f in folders
    ]
    return 1 if 1 in statuses else 0


def run_remove(checkout: Checkout, packages: Sequence[str], force: bool, dry_run: bool) -> int:
    """Remove packages of local/ once the AUR has caught up with them (or with force), with their rows."""
    if not packages:
        print("Usage: aur-packages local remove [--force] PACKAGE...", file=sys.stderr)
        return 2
    readme = checkout.root / "README.md"
    folders = local_of(checkout, packages)
    versions = aur_versions(checkout, folders)
    for folder in folders:
        base = folder.removeprefix("local/")
        theirs = versions.get(Srcinfo.load(checkout.root / folder).pkgbase)
        if local_status(checkout, folder, theirs) != 1 and not force:
            print(
                f"{base}: the AUR hasn't caught up with the package of local/ yet, --force removes it anyway",
                file=sys.stderr,
            )
            return 1
        if dry_run:
            print(f"Would remove {folder} and its README.md row")
            continue
        left = clean_ignored(folder)
        if left:
            print(
                f"{base}: untracked files in {folder} that its .gitignore doesn't ignore, "
                f"which may be your own; move or remove them first: {', '.join(left)}",
                file=sys.stderr,
            )
            return 1
        git("rm", "-r", "-q", "--", folder)
        lines = readme.read_text().splitlines()
        readme.write_text(
            "\n".join(line for line in lines if not line.startswith(f"| [{base}](local/{base}) |")) + "\n"
        )
        git("add", "README.md")
        summary = f"local: drop {base}" + (f", the AUR has {theirs}" if theirs else "")
        if run_git("commit", "-q", "-m", summary):
            return 1
        print(f"Removed {folder}")
    return 0
