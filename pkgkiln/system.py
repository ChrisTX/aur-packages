"""The system side of pkgkiln (docs/design/library.md, Who owns what): the build user, its folders,
and which code may run where.

A repository that belongs to root (its state in /var/lib/pkgkiln/repos) is built for by the build
user, pkgkiln, from the package's sysusers.d file: it owns the AUR's clones and runs everything that
touches untrusted code or data outside the chroot, so none of it reaches a person's home or keys. A
repository of an owning user, as before, keeps that user's folders. As root and as the build user,
only the installed package's code runs, never a checkout's, which its user could change.
"""

from __future__ import annotations

import os
import pwd
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from pkgkiln import network

BUILD_USER = "pkgkiln"
# The system's state of the repositories, root's
SYSTEM_STATE = Path("/var/lib/pkgkiln/repos")
# The build user's folders, from the package's tmpfiles.d file
AUR_CLONES = Path("/var/lib/pkgkiln/aur")
REGISTRY_CLONES = Path("/var/lib/pkgkiln/registries")
STAGING = Path("/var/cache/pkgkiln/staging")
# What pacman downloads in the chroots (build.devtools_pacman_conf)
CHROOT_CACHE = Path("/var/cache/pkgkiln/pacman")
KEYRING = Path("/var/lib/pkgkiln/keyring")
# The build user's home (system/pkgkiln.sysusers), where its commands start
BUILD_HOME = Path("/var/lib/pkgkiln/home")
# Runs a command (the arguments after the folder) in a folder ($0), its files readable by everyone
IN_FOLDER = 'umask 022 && cd "$0" && exec "$@"'


def pacman_caches() -> list[Path]:
    """The folders pacman keeps downloaded packages in (CacheDir), in the order it looks in them."""
    listing = subprocess.run(["pacman-conf", "CacheDir"], capture_output=True, text=True, check=True).stdout
    return [Path(line) for line in listing.splitlines() if line]


def system_repository(name: str) -> bool:
    """Whether a repository belongs to root: its state is the system's."""
    return (SYSTEM_STATE / name).is_dir()


def running_as_build_user() -> bool:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name == BUILD_USER
    except KeyError:
        return False


def sudo() -> list[str]:
    """How to change users: $AUR_PACMAN_AUTH, as for aurutils, else sudo."""
    return (os.environ.get("AUR_PACMAN_AUTH") or "sudo").split()


def as_build_user(command: list[str], cwd: Path = BUILD_HOME) -> list[str]:
    """A command as the build user, in cwd (its home), as it is when that's who runs it."""
    if running_as_build_user():
        return command
    # In its home: sudo keeps the folder it's run from, which the build user can't enter as a rule
    # (a checkout in someone's home), and git, for one, won't start there. sudo keeps the umask as
    # well: with a stricter one, like 027, the person couldn't read what the build user fetched
    return [*sudo(), "-u", BUILD_USER, "--", "sh", "-c", IN_FOLDER, str(cwd), *command]


def stoppable(command: Sequence[str], cwd: Path | None = None, env: Mapping[str, str] | None = None) -> int:
    """Run a command that takes long, through sudo as a rule, so that Ctrl-C stops the whole run and
    not only what runs innermost: its exit code, or KeyboardInterrupt once it has cleaned up.

    With a terminal as its input, sudo puts it into raw mode and hands Ctrl-C on as a character, to
    the innermost sudo's terminal: only the makepkg there would stop, which looks like a build that
    failed. Without, it stays a signal to everything in the foreground, which sudo hands on as well."""
    stopped = False
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL) as process:
        while True:
            try:
                code = process.wait()
                break
            except KeyboardInterrupt:
                # It got the signal too: makechrootpkg removes its locks and mounts
                stopped = True
    if stopped:
        raise KeyboardInterrupt
    return code


def git(clone: Path, *arguments: str) -> list[str]:
    """git in a clone, which may be another user's: git refuses those ("dubious ownership") unless
    they're named as safe."""
    return ["git", "-c", f"safe.directory={clone}", "-C", str(clone), *arguments]


def installed_module(folder: Path | None = None) -> bool:
    """Whether code is the installed package's: a root-owned folder in /usr nobody else can write to,
    never a checkout's, which its user could change."""
    folder = (folder or Path(__file__).parent).resolve()
    info = folder.stat()
    return info.st_uid == 0 and not info.st_mode & 0o022 and str(folder).startswith("/usr/")


def registry_clone(name: str, remote: str) -> Path:
    """The build user's clone of a registry, at its remote's current commit: cloned, or fetched and
    checked out, as it, in its folder. A registry is trusted as its remote has it (docs/design/
    library.md, Open questions); a maintainer's checkout is in a home the build user can't read."""
    if not remote:
        raise RuntimeError(f"The registry {name} has no remote in pkgkiln.toml ([registry] remote)")
    target = REGISTRY_CLONES / name
    if (target / ".git").is_dir():
        network.git(as_build_user(git(target, "fetch", "--quiet", "origin")), remote)
        subprocess.run(
            as_build_user(git(target, "checkout", "--quiet", "--force", "--detach", "origin/HEAD")),
            check=True,
        )
    else:
        network.git(as_build_user(["git", "clone", "--quiet", remote, str(target)]), remote)
    if not os.access(target, os.R_OK | os.X_OK):
        # Else it would pass for a registry without packages
        raise RuntimeError(f"Can't read {target}, the build user's clone of the registry {name}")
    return target


def staging(repository: str) -> Path:
    """The staging folder of a repository: what the build user built for it, until published."""
    return STAGING / repository


def summary_file(repository: str) -> Path:
    """The preparation's summary (sync --prepare), next to the staging folder; gone once published."""
    return STAGING / f"{repository}.json"
