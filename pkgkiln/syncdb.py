"""A copy of pacman's sync databases of one's own, as current as the mirrors, as checkupdates has it:
Arch Linux's packages as the next pacman -Syu will find them, without root, and without touching the
system's databases, which a refresh without the upgrade would leave ready for a partial one.

What sync, its preparation and status decide on (docs/design/library.md, Rebuilds): the chroots build
against the current packages anyway, and a package that needs a rebuild for the next upgrade (an
nginx module, at nginx's next version) has to be ready before it.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
from pathlib import Path

UPDATE = re.compile(r"^(?P<name>\S+) (?P<old>\S+) -> (?P<new>\S+)$")


def host() -> Path:
    """The system's own databases (DBPath of pacman.conf)."""
    path = subprocess.run(["pacman-conf", "DBPath"], capture_output=True, text=True, check=True).stdout
    return Path(path.strip())


def own() -> Path:
    """The copy of the user running pkgkiln."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "pkgkiln" / "pacman"


def newest(folder: Path) -> float:
    """When the newest sync database of a DBPath was made, 0 without any."""
    return max((path.stat().st_mtime for path in (folder / "sync").glob("*.db")), default=0)


def refresh() -> Path:
    """Bring one's own copy up to date and return its DBPath. When that fails, e.g. without a network,
    whichever has the newer databases: the copy of an earlier run or the system's."""
    system, copy = host(), own()
    copy.mkdir(parents=True, exist_ok=True)
    # The installed packages, for what the upgrade would change
    if not (copy / "local").is_symlink():
        (copy / "local").symlink_to(system / "local")
    with (copy / "lock").open("w") as lock:
        # Not pacman's own lock, which an interrupted run would leave behind
        fcntl.flock(lock, fcntl.LOCK_EX)
        (copy / "db.lck").unlink(missing_ok=True)
        result = subprocess.run(
            [
                "fakeroot", "--", "pacman", "-Sy", "--noconfirm", "--disable-sandbox-filesystem",
                "--dbpath", str(copy), "--logfile", "/dev/null",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )  # fmt: skip
    if result.returncode == 0:
        return copy
    reason = (result.stderr.strip().splitlines() or ["pacman failed"])[-1]
    print(f"warning: couldn't refresh the sync databases: {reason}", file=sys.stderr)
    return copy if newest(copy) > newest(system) else system


def updates(dbpath: Path) -> list[dict[str, str]]:
    """What pacman -Syu would upgrade with a DBPath's databases: each package with its version now and
    then, without those pacman.conf ignores."""
    result = subprocess.run(
        ["pacman", "-Qu", "--color", "never", "--dbpath", str(dbpath)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
        check=False,
    )
    # An ignored one ends in [ignored]
    return [match.groupdict() for line in result.stdout.splitlines() if (match := UPDATE.match(line))]
