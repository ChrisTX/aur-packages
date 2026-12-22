"""One run at a time where runs would get in each other's way: on a repository (sync, build --add, the
preparation), its staging folder, and the root of a chroot.

The locks are the kernel's (flock), gone with the process that holds them, so a run that was killed
leaves none behind. They're taken on what is there already, folders included, opened for reading: that
way the build user and the people who publish can take the same one on what belongs to root.
"""

from __future__ import annotations

import fcntl
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class Busy(Exception):
    """Another run holds the lock."""


def holder(path: Path, locks: Path = Path("/proc/locks")) -> str:
    """Who holds the lock of a path, as far as the kernel tells: "sync --prepare (process 42, since
    22:48)", or nothing. By the inode only, as btrfs gives /proc/locks another device than stat."""
    try:
        inode = str(path.stat().st_ino)
        for line in locks.read_text().splitlines():
            fields = line.split()
            # "1: FLOCK ADVISORY WRITE 42 00:28:4041292 0 EOF"; those waiting have a -> after the number
            if fields[1] != "FLOCK" or fields[5].rsplit(":", 1)[-1] != inode:
                continue
            process = Path("/proc") / fields[4]
            command = process.joinpath("cmdline").read_text().rstrip("\0").split("\0")
            start = next((i for i, word in enumerate(command) if "pkgkiln" in Path(word).name), None)
            if start is None:
                continue
            words = " ".join([Path(command[start]).name, *command[start + 1 :]])
            since = time.strftime("%H:%M", time.localtime(process.stat().st_mtime))
            return f"{words} (process {fields[4]}, since {since})"
    except OSError, IndexError:
        pass  # gone in the meantime
    return ""


@contextmanager
def held(path: Path, what: str, wait: bool = True) -> Iterator[None]:
    """Hold the lock of a file or folder. If another run has it, say so and wait for it, or without
    wait, raise Busy."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            busy = f"Another run is using {what}: {holder(path) or 'unknown'}"
            if not wait:
                raise Busy(busy) from None
            print(f"{busy}\nWaiting until it's done, Ctrl-C stops waiting", file=sys.stderr)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def repository(name: str, wait: bool = True) -> Iterator[None]:
    """Hold the lock of a repository, from the plan until what was built is published: its state's
    folder, which only its owner's runs would have to create."""
    from pkgkiln.repostate import state_dir  # here: it imports build, which imports this module

    folder = state_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    with held(folder, f"the repository {name}", wait):
        yield
