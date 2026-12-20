"""The AUR's packages of the system's aurutils repository that need a look: orphaned, flagged out of
date, gone from the AUR, or newer in the repository than on the AUR (built from a changed PKGBUILD,
which a rebuild from the AUR would downgrade). Not ours, whose packages this repository keeps.

How long ago a package was last updated says nothing by itself: many have just had no release since.
"""

import sys
import time
from collections.abc import Callable
from typing import Any

from aur_packages import maintainers
from aur_packages.build import VCS_SUFFIXES, SystemRepo, newer
from aur_packages.repo import Checkout
from aur_packages.srcinfo import Srcinfo
from aur_packages.unneeded import Entry, read_database


def our_names(checkout: Checkout) -> set[str]:
    """Every pkgname of our packages, local/ and overrides/ included."""
    return {
        name for folder in checkout.package_dirs() for name in Srcinfo.load(checkout.root / folder).packages
    }


def findings(
    entries: dict[str, Entry], ours: set[str], info: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """What needs a look at each pkgbase of the repository that isn't ours, by pkgbase; info is the
    AUR's packages by pkgbase (maintainers.aur_info)."""
    bases: dict[str, Entry] = {}
    for name, entry in sorted(entries.items()):
        if not entry.debug:
            bases.setdefault(entry.base, entry)
    skipped = {entries[name].base for name in ours if name in entries}
    found: dict[str, list[str]] = {}
    for base, entry in sorted(bases.items()):
        if base in skipped:
            continue
        package = info.get(base)
        if package is None:
            found[base] = ["not on the AUR any more"]
            continue
        notes = []
        if package["Maintainer"] is None:
            notes.append("orphaned")
        if package["OutOfDate"]:
            notes.append(
                f"flagged out of date since {time.strftime('%Y-%m-%d', time.gmtime(package['OutOfDate']))}"
            )
        if not base.endswith(VCS_SUFFIXES) and newer(entry.version, package["Version"]):
            notes.append(f"newer here than the AUR's {package['Version']}, built from a changed PKGBUILD")
        if notes:
            found[base] = notes
    return found


def notes(checkout: Checkout) -> list[dict[str, str]]:
    """The findings as notes of the tray's daily check, one per finding, with the package's page on the
    AUR: their reference has the finding, so that dismissing one keeps it away only while it lasts,
    not a later flag or version. Raises what finding the repository or asking the AUR raises."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    ours = our_names(checkout)
    names = sorted({entry.base: name for name, entry in entries.items() if not entry.debug}.values())
    found = findings(entries, ours, maintainers.aur_info([name for name in names if name not in ours]))
    return [
        {
            "folder": base,
            "reference": f"aur {note}",
            "message": note,
            "url": f"https://aur.archlinux.org/pkgbase/{base}",
        }
        for base, base_notes in found.items()
        for note in base_notes
    ]


def run_aur_status(
    checkout: Checkout, aur_info: Callable[[list[str]], dict[str, dict[str, Any]]] = maintainers.aur_info
) -> int:
    """List the AUR's packages of the aurutils repository that need a look."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    ours = our_names(checkout)
    names = sorted({entry.base: name for name, entry in entries.items() if not entry.debug}.values())
    found = findings(entries, ours, aur_info([name for name in names if name not in ours]))
    if not found:
        print(f"The AUR's packages in {system.name} are maintained and up to date", file=sys.stderr)
        return 0
    for base, notes in found.items():
        version = next(entry.version for entry in entries.values() if entry.base == base)
        print(f"{base} {version}: {'; '.join(notes)}")
    sys.stdout.flush()  # the list before the hint, on a terminal where both go
    print(
        "Orphaned or out of date: adopt it (local/ until the AUR hands it over), or ask its "
        "maintainer; newer here: local/ keeps the changed PKGBUILD",
        file=sys.stderr,
    )
    return 0
