"""pkgkiln up: the whole upgrade in one command. sync builds and publishes what is due, pacman upgrades
the system with the rebuilds (reinstall --upgrade), and then what still runs from before it is named
(restart.py).

pacman may replace pkgkiln and Python themselves under this process, so everything it needs after that
is imported at the top."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Sequence

from pkgkiln import reinstall, restart, style
from pkgkiln.build import auth, local_repositories
from pkgkiln.repo import package_name

INTERRUPTED = 130


def finish(command: Sequence[str]) -> int:
    """Run pacman to its end: Ctrl-C reaches it as well, and it stops by itself where that's safe,
    while Python would kill it a moment later."""
    with subprocess.Popen(command) as process:
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:
                continue


def anyway() -> bool:
    """Whether to upgrade although sync failed: a single package that doesn't build shouldn't keep the
    system from its updates, but it may be one the upgrade breaks."""
    choices = {"y": "upgrade the system anyway", "Enter": "stop here"}
    try:
        return input(style.question("sync didn't do everything", choices)).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def run_up(
    sync: Callable[[], int],
    interactive: bool,
    dry_run: bool = False,
    check: bool = False,
    requested: Sequence[str] = (),
) -> int:
    """Build, upgrade, and say what's left; with dry_run show the first two only, with check do only
    the last. The packages requested, which sync was given, are installed with the upgrade."""

    def heading(text: str) -> None:
        print(style.heading(text), flush=True)

    if not check:
        ours = bool(local_repositories())  # a machine without its own repository only upgrades
        if ours:
            heading("Building what you named" if requested else "Building what's due")
            status = sync()
            if status == INTERRUPTED or (status and not (interactive and not dry_run and anyway())):
                return status
        names = reinstall.names_to_reinstall() if ours else []
        extra = reinstall.targets_for(requested) if ours else [package_name(name) for name in requested]
        targets = list(dict.fromkeys([*names, *extra])) if requested else names
        if dry_run:
            print(" ".join([*auth(), *reinstall.upgrade_command(targets)]))
            return 0
        heading("Upgrading the system with pacman")
        reinstall.say_rebuilt(names)
        sys.stderr.flush()
        if status := finish([*auth(), *reinstall.upgrade_command(targets)]):
            return status
    heading("What's left to do")
    return restart.run_check(interactive)
