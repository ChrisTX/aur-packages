"""The repo commands: the explicit packages of the system's aurutils repository, and taking out what
nothing explicit needs (docs/design/library.md, step 3).

Like pacman's install reasons: a package is explicit when asked for, else only needed by others;
autoremove takes out what no explicit package needs, to run or to build, with its files, through the
database writer of repodb under repo-add's lock, signed like the database.
"""

import sys
from collections.abc import Sequence
from pathlib import Path

from aur_packages import repodb, signing
from aur_packages.build import BuildError, SystemRepo
from aur_packages.repostate import RepoState
from aur_packages.unneeded import installed_packages, read_database


def known(names: Sequence[str], packages: set[str], repository: str) -> bool:
    """Whether every name is a package of the repository; says which aren't."""
    unknown = sorted(set(names) - packages)
    if unknown:
        print(f"Not in {repository}: {' '.join(unknown)}", file=sys.stderr)
    return not unknown


def run_list(explicit_only: bool, unneeded_only: bool) -> int:
    """The packages of the repository, each with its reason: explicit, or needed by others, or
    unneeded (what autoremove takes out)."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    state = RepoState.load(system.name)
    unneeded = set(state.unneeded(entries)) if state.exists else set()
    for name in sorted(entries):
        reason = "explicit" if name in state.explicit else "unneeded" if name in unneeded else "dependency"
        if (explicit_only and reason != "explicit") or (unneeded_only and reason != "unneeded"):
            continue
        print(f"{name} {entries[name].version} ({reason})")
    if not state.exists:
        print(
            f"{system.name} has no explicit packages yet: repo explicit --from-installed marks the "
            "installed ones, repo explicit NAME… others",
            file=sys.stderr,
        )
    return 0


def run_mark(names: Sequence[str], explicit: bool, from_installed: bool = False) -> int:
    """Mark packages as explicit (with from_installed, those installed on this host) or as needed by
    others only."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    if not names and not from_installed:
        print("aur-packages repo: expected packages", file=sys.stderr)
        return 2
    if not known(names, set(entries), system.name):
        return 1
    state = RepoState.load(system.name)
    chosen = set(names)
    if from_installed:
        chosen |= installed_packages() & set(entries)
    if explicit:
        state.mark_explicit(chosen)
    else:
        state.mark_dependency(chosen)
    state.save()
    reason = "explicit" if explicit else "only needed by others"
    print(
        f"Marked {len(chosen)} packages of {system.name} {reason} ({len(state.explicit)} explicit)",
        file=sys.stderr,
    )
    return 0


def run_autoremove(dry_run: bool) -> int:
    """Take out the packages of the repository that no explicit package needs, with their files."""
    system = SystemRepo.find()
    state = RepoState.load(system.name)
    if not state.exists:
        # Without an explicit list nothing is needed, and everything would go
        print(
            f"{system.name} has no explicit packages yet, autoremove would take out everything: "
            "repo explicit --from-installed marks the installed ones first",
            file=sys.stderr,
        )
        return 1
    entries = read_database(system.db)
    names = state.unneeded(entries)
    if not names:
        print(f"Every package of {system.name} is needed", file=sys.stderr)
        return 0
    for name in names:
        entry = entries[name]
        print(f"{name} {entry.version}" + (" (debug package)" if entry.debug else ""))
    if dry_run:
        return 0
    signed = system.signed()
    try:
        system.check(signed)
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    files: list[Path] = []
    with system.locked():
        database = repodb.Database.load(system.db)
        for name in names:
            if (package := database.remove(name)) is not None and (filename := package.field("FILENAME")):
                files += [system.root / filename, system.root / f"{filename}.sig"]
        database.write(signing.sign if signed else None)
        for path in files:
            path.unlink(missing_ok=True)
    state.forget_missing(read_database(system.db))
    state.save()
    print(
        f"Removed {len(names)} packages from {system.name}, pacman -Syu syncs its database",
        file=sys.stderr,
    )
    return 0


def run_clean() -> int:
    """Delete the package files the database doesn't list, older than it (SystemRepo.remove_unlisted)."""
    system = SystemRepo.find()
    removed = system.remove_unlisted()
    if not removed:
        print(f"{system.name}'s folder has no files its database doesn't list", file=sys.stderr)
    return 0
