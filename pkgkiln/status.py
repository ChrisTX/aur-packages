"""pkgkiln status: what the system repository has for the person using it (docs/design/library.md,
Preparing and publishing): what the preparation staged and what waits for a review, the installed
packages rebuilt at the same version (reinstall), the rebuilds due, the AUR's packages to look at
(aur-status), and what pacman -Syu would upgrade, with the rebuilds it needs first. All against the
mirrors' current databases, in a copy of the user's (syncdb.py). With --state the same goes to
~/.local/state/pkgkiln/status.json, which the tray shows; a user timer runs it every few hours.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from pkgkiln import aurstatus, aurweb, lookup, rebuild, reinstall, resolve, restart, review, syncdb, vcs
from pkgkiln import system as system_side
from pkgkiln.build import BuildError, SystemRepo
from pkgkiln.registries import LocalRegistry, Registries
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.state import state_file
from pkgkiln.unneeded import Entry, read_database


def status_file() -> Path:
    """The tray's file of the user's side, next to the maintainer's update check."""
    return state_file().with_name("status.json")


def prepared(repository: str) -> dict[str, Any] | None:
    """The preparation's summary of a repository that belongs to root (sync --prepare), if any."""
    path = system_side.summary_file(repository)
    try:
        found = json.loads(path.read_text())
    except OSError, ValueError:
        return None
    return found if isinstance(found, dict) else None


def new_commits(checkout: Checkout, repository: str, entries: dict[str, Entry]) -> dict[str, str]:
    """The VCS packages of the repository whose remote has new commits since their last build, with
    the commit it's at. The AUR's by their clones as they are: only a review fetches those."""
    names = {e.base: name for name, e in entries.items() if not e.debug and e.base.endswith(vcs.SUFFIXES)}
    ours = {c.base: c for c in LocalRegistry("ours", checkout).lookup(list(names.values())).values()}
    clones = lookup.clones_dir(system_side.system_repository(repository))
    packages = {}
    for base in names:
        if base in ours and (folder := ours[base].folder):
            packages[base] = Srcinfo.load(folder)
        elif (clones / base / ".git").is_dir():
            clone = clones / base
            packages[base] = Srcinfo.parse(
                review.git(clone, "show", f"{review.fetched_head(clone)}:.SRCINFO")
            )
    moved = vcs.moved(packages, RepoState.load(repository).vcs)
    return {item.base: item.remote[:12] for item in sorted(moved, key=lambda item: item.base)}


def gather(checkout: Checkout, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """The repository's status; the AUR's notes of the previous one where the AUR can't be asked."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    try:
        aur = aurstatus.notes(checkout)
    except Exception:  # noqa: BLE001 (the AUR unreachable, whatever the error)
        aur = (previous or {}).get("aur") or []
    databases = syncdb.refresh()
    satisfier = resolve.system_satisfier(databases)
    held = rebuild.unmet(entries, satisfier)
    try:
        stuck = rebuild.stuck(held, Registries.default(checkout))
    except aurweb.AurError:
        stuck = rebuild.stuck(held, Registries([LocalRegistry("ours", checkout)]))
    installed = reinstall.installed_entries()
    files_database = system.root / f"{system.name}.files"
    broken = rebuild.broken(entries, satisfier, files_database, without=stuck)
    return {
        "checked": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "repository": system.name,
        "checkout": str(checkout.root),
        "prepared": prepared(system.name),
        "registry": checkout.config().name,
        "reinstall": reinstall.rebuilt(entries, installed),
        "rebuilds": rebuild.due(
            entries,
            system.root,
            satisfier,
            ignore=checkout.config().rebuild_ignore,
            files_database=files_database,
            files={path.name for path in system.root.iterdir()},
            without=stuck,
        ),
        # What an upgrade now would stop at, or leave broken
        "first": sorted({entries[n].base for n in entries if n in installed} & set(broken)),
        "stuck": stuck,
        "commits": new_commits(checkout, system.name, entries),
        "updates": syncdb.updates(databases),
        "replaced_kernel": restart.replaced_kernel(),
        "aur": aur,
    }


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count != 1 else ''}"


def failing(summary: dict[str, Any]) -> list[str]:
    """The packages the preparation fails to build, with when it tries them again, a line each."""
    return [
        f"{base}: failed {plural(failure['times'], 'time')}, tried again after "
        f"{datetime.datetime.fromisoformat(failure['again']).astimezone():%d %b %H:%M}"
        for base, failure in (summary.get("failures") or {}).items()
    ]


def lines(status: dict[str, Any]) -> list[str]:
    """The status as text."""
    found = [f"{status['repository']}, checked {status['checked']}"]
    if summary := status.get("prepared"):
        found.append(
            f"Prepared {summary.get('time', '')}: {plural(len(summary.get('ready', [])), 'file')} ready to "
            f"publish, {plural(len(summary.get('waiting', [])), 'package')} waiting for a review"
            + (", the build failed" if summary.get("failed") else "")
            + " (pkgkiln sync publishes them)"
        )
        found += [f"  waiting: {base}" for base in summary.get("waiting", [])]
        found += [f"  {failure}" for failure in failing(summary)]
    if status["reinstall"]:
        found.append(f"To reinstall (pkgkiln reinstall): {' '.join(status['reinstall'])}")
    found += [f"Rebuild due: {base}: {reason}" for base, reason in sorted(status["rebuilds"].items())]
    found += [
        f"Needs a new PKGBUILD: {name} is held at {dependency}, which nothing has any more"
        for name, dependency in sorted(status.get("stuck", {}).items())
    ]
    if commits := status.get("commits"):
        found.append(f"New commits (pkgkiln sync): {' '.join(commits)}")
    if updates := status.get("updates"):
        found.append(f"{plural(len(updates), 'package')} to upgrade (pacman -Syu):")
        found += [f"  {update['name']} {update['old']} -> {update['new']}" for update in updates]
    if first := status.get("first"):
        found.append(f"To build before that upgrade (pkgkiln sync): {' '.join(first)}")
    if kernel := status.get("replaced_kernel"):
        found.append(f"Restart the computer: the running kernel, {kernel}, has been replaced")
    found += [f"AUR: {note['folder']}: {note['message']}" for note in status["aur"]]
    return found


def write(status: dict[str, Any]) -> Path:
    """Replace the tray's file in one step."""
    path = status_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".status.", delete=False) as file:
        file.write(json.dumps(status, indent=2) + "\n")
    os.replace(file.name, path)
    return path


def run_status(checkout: Checkout, state: bool) -> int:
    """Print the repository's status, and with state write it for the tray."""
    path = status_file()
    try:
        previous = json.loads(path.read_text()) if path.exists() else None
    except ValueError:
        previous = None
    try:
        status = gather(checkout, previous)
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    print("\n".join(lines(status)))
    if state:
        print(f"Wrote {write(status)}", file=sys.stderr)
    return 0
