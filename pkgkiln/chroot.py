"""Clean-chroot builds with devtools, without aurutils' aur build and aur chroot
(docs/design/library.md, step 5).

As aur chroot does: a chroot's root is created once (mkarchroot, with its base packages) and updated
(arch-nspawn pacman -Syu with its pacman.conf, which has the private repository of the build); then
each package is built with makechrootpkg -cu in a copy of the root, the repositories of file:// servers
bound read-only, packages to preinstall given with -I, into a temporary PKGDEST, and the packages are
added to the private repository with repodb. Unlike aur build, a chroot is updated once per run, not
before every package. The commands that need root go through $AUR_PACMAN_AUTH, else sudo, with the
environment makepkg needs passed on, as aur chroot does.
"""

import os
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from pkgkiln import locks, repodb, system

# The variables makechrootpkg passes on to makepkg, which sudo would drop (aur chroot's list)
PASSED_ON = (
    "SRCDEST",
    "SRCPKGDEST",
    "PKGDEST",
    "LOGDEST",
    "MAKEFLAGS",
    "PACKAGER",
    "GNUPGHOME",
    "SSH_AUTH_SOCK",
)


def run(command: list[str], cwd: Path | None = None, env: Mapping[str, str] | None = None) -> None:
    """One of devtools' commands, which has to succeed; Ctrl-C stops the run (system.stoppable)."""
    if code := system.stoppable(command, cwd, env):
        raise subprocess.CalledProcessError(code, command)


# Updates a chroot's root, without the lock of a pacman that was killed there (Ctrl-C, which
# systemd-nspawn gets twice, from the terminal and from sudo, and kills on the second; a power cut):
# none can be running, as systemd-nspawn runs one container at a time in a folder
UPDATE = "rm -f /var/lib/pacman/db.lck && exec pacman -Syu --noconfirm"


def auth() -> list[str]:
    """The command that runs another as root: $AUR_PACMAN_AUTH, else sudo, as for aurutils."""
    return shlex.split(os.environ.get("AUR_PACMAN_AUTH", "")) or ["sudo"]


def auth_with_environment() -> list[str]:
    """auth(), passing on PASSED_ON: sudo --preserve-env, run0 --setenv."""
    command = auth()
    if command[0] == "sudo":
        return [*command, f"--preserve-env={','.join(PASSED_ON)}"]
    if command[0] == "run0":
        return [*command, *(f"--setenv={name}" for name in PASSED_ON)]
    return command


@dataclass
class Chroot:
    """A container to build in: its folder (with root/ inside), its pacman.conf and makepkg.conf, the
    packages its root is created with, and folders it binds read-only besides the file:// servers."""

    directory: Path
    pacman_conf: Path
    makepkg_conf: Path
    base_packages: tuple[str, ...] = ("base-devel",)
    binds: tuple[Path, ...] = ()
    prepared: bool = field(default=False, compare=False)
    # Whether creating or updating the root failed, which no package can build after
    failed: bool = field(default=False, compare=False)

    @property
    def root(self) -> Path:
        return self.directory / "root"

    def file_binds(self) -> list[str]:
        """The folders to bind read-only: those given, and the file:// servers of its pacman.conf that
        aren't a CacheDir (which arch-nspawn binds itself)."""
        found = [str(path) for path in self.binds]
        if not self.pacman_conf.exists():
            return found
        caches: set[str] = set()
        listing = subprocess.run(
            ["pacman-conf", "--config", str(self.pacman_conf)], capture_output=True, text=True, check=True
        ).stdout
        for line in listing.splitlines():
            key, _, value = (part.strip() for part in line.partition("="))
            if key == "CacheDir":
                caches.add(value.rstrip("/") + "/")
            elif key == "Server" and value.startswith("file://"):
                path = value.removeprefix("file://")
                if path.rstrip("/") + "/" not in caches and path not in found:
                    found.append(path)
        return found

    def cache_dirs(self) -> list[Path]:
        """The CacheDirs of its pacman.conf."""
        if not self.pacman_conf.exists():
            return []
        command = ["pacman-conf", "--config", str(self.pacman_conf), "CacheDir"]
        listing = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        return [Path(line) for line in listing.splitlines() if line]

    def prepare_commands(self) -> list[list[str]]:
        """The commands that create the root if it's missing, and update it."""
        commands = []
        # Where pacman downloads to in the container, which systemd-nspawn binds only if it's there
        for cache in self.cache_dirs()[:1]:
            if not cache.is_dir():
                commands.append([*auth(), "install", "-d", "-m", "755", str(cache)])
        if not self.root.is_dir():
            # The package's tmpfiles.d has the usual ones: the build user may only run devtools' tools
            if not self.directory.is_dir():
                commands.append([*auth(), "install", "-d", "-m", "755", str(self.directory)])
            commands.append(
                [*auth(), "mkarchroot", "-C", str(self.pacman_conf), "-M", str(self.makepkg_conf), str(self.root),
                 *self.base_packages]
            )  # fmt: skip
        commands.append(
            [*auth(), "arch-nspawn", "-C", str(self.pacman_conf), "-M", str(self.makepkg_conf), str(self.root),
             *(f"--bind-ro={path}" for path in self.file_binds()), "sh", "-c", UPDATE]
        )  # fmt: skip
        return commands

    def prepare(self) -> None:
        """Create the root if it's missing, and update it: once per run."""
        if self.prepared:
            return
        self.failed = True
        *create, update = self.prepare_commands()
        for command in create:
            run(command)
        # devtools' own lock of the root, as its archbuild takes it: mkarchroot creates it, and
        # makechrootpkg holds it while it copies the root, which must not be half updated then
        lock = Path(f"{self.root}.lock")
        with locks.held(lock, f"the chroot {self.root}") if lock.exists() else nullcontext():
            run(update)
        self.prepared, self.failed = True, False

    def build_command(self, preinstall: Sequence[str] = (), nocheck: bool = False) -> list[str]:
        """makechrootpkg in a clean, updated copy of the root (-c -u), with the binds and the packages
        to preinstall; with nocheck, makepkg doesn't run check() nor install checkdepends."""
        return [
            *auth_with_environment(),
            "makechrootpkg",
            "-r",
            str(self.directory),
            *(f"-D{path}" for path in self.file_binds()),
            "-c",
            "-u",
            *(argument for package in preinstall for argument in ("-I", package)),
            *(["--", "--nocheck"] if nocheck else []),
        ]

    def build(
        self,
        folder: Path,
        preinstall: Sequence[str] = (),
        gnupghome: str | None = None,
        nocheck: bool = False,
    ) -> list[Path]:
        """Build the package of a folder; its package files, in a temporary folder the caller empties
        by moving them (add)."""
        self.prepare()
        output = Path(tempfile.mkdtemp(prefix="pkgkiln-build-"))
        output.chmod(0o755)
        environment = {**os.environ, "PKGDEST": str(output)}
        if gnupghome:
            environment["GNUPGHOME"] = gnupghome
        try:
            run(self.build_command(preinstall, nocheck), folder, environment)
        except KeyboardInterrupt:
            shutil.rmtree(output, ignore_errors=True)
            raise
        return sorted(
            path for path in output.iterdir() if ".pkg.tar" in path.name and not path.name.endswith(".sig")
        )


def add(repo: Path, name: str, files: Sequence[Path]) -> list[Path]:
    """Move package files into a private repository and add them to its database (repodb, under
    repo-add's lock, unsigned: the system's repository signs what it gets); their new paths."""
    moved = []
    for file in files:
        target = repo / file.name
        shutil.move(file, target)
        moved.append(target)
        if not any(file.parent.iterdir()):
            file.parent.rmdir()
    database = repodb.Database.load(repo / f"{name}.db.tar.gz")
    with repodb.locked(database.path):
        database = repodb.Database.load(repo / f"{name}.db.tar.gz")
        for target in moved:
            database.add(repodb.from_file(target))
        database.write()
    return moved


def shown(command: Sequence[str]) -> str:
    """A command as -n prints it."""
    return shlex.join(command)
