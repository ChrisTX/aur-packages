"""Rebuilds: the packages of the repository that need building again without a new version of their
own (docs/design/library.md, Rebuilds), from their metadata rather than the files on disk.

checkrebuild (rebuild-detector) guesses from the installed files, and gets two kinds of ours wrong: it
reports game plugins, whose libraries link to the game's own (tier1_i486.so), which the game server
provides at runtime and no package ever has; and it misses powershell, which copies the DLLs of our
.NET packages into its own folder without linking to anything. Due here:

- built against an older version of ours: every package records its build environment in its
  .BUILDINFO (installed = …); one of its dependencies there that the repository has in another
  version, or the same version built later than the package, makes it due. What counts is what a
  build takes in: its makedepends and what those need to run, within the repository, by name or
  provides (powershell copies the DLLs of powershell-build-deps' dependencies); a chroot can hold
  more than a package needs, and a runtime dependency that changes needs no rebuild (a library it
  links to is the soname check's). Arch Linux's packages don't count, Arch rebuilds for its own
  changes; checkdepends and what pkgkiln.toml ignores ([rebuild] ignore) don't either.
- a soname it links to that nothing provides any more (depend = libfoo.so=1-64), as Arch's sogrep
  finds them; the game's libraries were never declared.
- a package the database lists whose file is gone from the repository's folder, a -debug one's
  included, e.g. after a clean-up of pacman's cache that had the folder as one (paccache -k0).
- files in an interpreter's versioned folder that isn't the current one (usr/lib/python3.13 once
  Python is 3.14), from the repository's files database.

The .BUILDINFO, the first member of the archive, is read once per build and kept in a cache of the
user's, by file name and build date: a rebuild at the same version has the same file name.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tarfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from pkgkiln import repodb
from pkgkiln.unneeded import Entry

SONAME = re.compile(r"^[^<>=]+\.so(=.*)?$")
PYTHON_FOLDER = re.compile(r"usr/lib/(python3\.\d+)/")


def bare(dependency: str) -> str:
    """A dependency's name, without its version or description."""
    return re.split(r"[<>=:]", dependency, maxsplit=1)[0]


def cache_file() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "pkgkiln" / "buildinfo.json"


def installed(buildinfo: str) -> dict[str, str]:
    """The build environment of a .BUILDINFO: each installed package's name and version."""
    found = {}
    for line in buildinfo.splitlines():
        if line.startswith("installed = "):
            # name-pkgver-pkgrel-arch, the name with hyphens of its own
            name, version, release, _ = line.removeprefix("installed = ").rsplit("-", 3)
            found[name] = f"{version}-{release}"
    return found


def read_buildinfo(path: Path) -> dict[str, str]:
    """A package file's build environment, from its .BUILDINFO, the first member of the archive."""
    try:
        with tarfile.open(path, "r|*") as archive:
            for member in archive:
                if member.name == ".BUILDINFO":
                    content = archive.extractfile(member)
                    return installed(content.read().decode()) if content else {}
                if not member.name.startswith("."):
                    break
    except OSError, tarfile.TarError:
        pass
    return {}


class BuildinfoCache:
    """The build environments of package files, by file name and build date (key), kept between runs."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or cache_file()
        try:
            self.data: dict[str, dict[str, str]] = json.loads(self.path.read_text())
        except OSError, ValueError:
            self.data = {}
        self.changed = False

    @staticmethod
    def key(entry: Entry) -> str:
        return f"{entry.filename} {entry.builddate}"

    def get(self, root: Path, entry: Entry) -> dict[str, str]:
        key = self.key(entry)
        if key not in self.data:
            found = read_buildinfo(root / entry.filename)
            if not found:
                # Unreadable now, perhaps not the next time
                return found
            self.data[key] = found
            self.changed = True
        return self.data[key]

    def save(self, keep: Collection[str]) -> None:
        """Write the cache, with only the builds (keys) of the repository now."""
        if not self.changed:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {name: value for name, value in self.data.items() if name in keep}
        self.path.write_text(json.dumps(data, sort_keys=True))


def python_folders(files_database: Path) -> dict[str, set[str]]:
    """The interpreter folders (python3.N) each package of the repository has files in."""
    found: dict[str, set[str]] = {}
    if not files_database.exists():
        return found
    for folder, name, text in repodb.members(files_database):
        if name == "files" and (folders := set(PYTHON_FOLDER.findall(text))):
            found[folder] = folders
    return found


def needed(entry: Entry, entries: Mapping[str, Entry], providers: Mapping[str, str]) -> set[str]:
    """What a package's build takes in from the repository: its makedepends, and what those need to
    run, by name or what they provide."""
    found: set[str] = set()
    wanted = [bare(item) for item in entry.makedepends]
    while wanted:
        name = providers.get(wanted.pop(), "")
        if name and name not in found and name != entry.name:
            found.add(name)
            wanted += [bare(item) for item in entries[name].depends]
    return found


def due(
    entries: Mapping[str, Entry],
    root: Path,
    satisfier: Callable[[str], str | None],
    ignore: Mapping[str, Collection[str]] | None = None,
    checkdepends: Mapping[str, Collection[str]] | None = None,
    files_database: Path | None = None,
    cache: BuildinfoCache | None = None,
    files: Collection[str] | None = None,
    python: str = f"python{sys.version_info.major}.{sys.version_info.minor}",
) -> dict[str, str]:
    """The pkgbases of the repository due for a rebuild, each with its first reason; files are the names
    of those in its folder, if what's missing counts."""
    ignore, checkdepends = ignore or {}, checkdepends or {}
    cache = cache or BuildinfoCache()
    # A soname's version is part of it (libfoo.so=1-64): a bump to 2 doesn't provide 1
    provided = {item for entry in entries.values() for item in [entry.name, *entry.provides]}
    folders = python_folders(files_database) if files_database else {}
    # Names and what's provided, to the package of the repository that has them (its own name first)
    providers = {bare(item): name for name, entry in entries.items() for item in entry.provides}
    providers.update({name: name for name in entries})
    reasons: dict[str, str] = {}
    if files is not None:
        for name, entry in sorted(entries.items()):
            if entry.filename and entry.filename not in files:
                reasons.setdefault(entry.base, f"the file of {name} is missing from the repository")
    for name, entry in sorted(entries.items()):
        if entry.base in reasons or not entry.filename or name.endswith("-debug"):
            continue
        skipped = {*ignore.get(name, ()), *ignore.get(entry.base, ()), *checkdepends.get(entry.base, ())}
        environment = cache.get(root, entry)
        dependencies = needed(entry, entries, providers)
        for dependency, version in sorted(environment.items()):
            ours = entries.get(dependency)
            if (
                ours is None
                or ours.base == entry.base
                or dependency in skipped
                or dependency not in dependencies
            ):
                continue
            if repodb.vercmp(ours.version, version) != 0:
                reasons[entry.base] = (
                    f"built against {dependency} {version}, the repository has {ours.version}"
                )
                break
            if ours.builddate > entry.builddate:
                reasons[entry.base] = f"built against {dependency} {version}, built again since"
                break
        if entry.base in reasons:
            continue
        for dependency in entry.depends:
            if SONAME.match(dependency) and dependency not in provided and satisfier(dependency) is None:
                reasons[entry.base] = f"links to {dependency}, which nothing provides any more"
                break
        if entry.base in reasons:
            continue
        stale = sorted(folders.get(f"{name}-{entry.version}", set()) - {python})
        if stale:
            reasons[entry.base] = (
                f"has files in usr/lib/{stale[0]}, Python is {python.removeprefix('python')}"
            )
    cache.save({cache.key(entry) for entry in entries.values()})
    return reasons
