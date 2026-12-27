"""The checkout and its packages: in packages/<kind>/<name> (the registry's layout, docs/design/
library.md), or before it the AUR's at the top level, local/ and overrides/."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pkgkiln import registry

# The .gitignore of every package (CONTRIBUTING.md), toptal's archlinuxpackages template, which
# each one may add its own lines to
GITIGNORE = """\
# Created by https://www.toptal.com/developers/gitignore/api/archlinuxpackages
# Edit at https://www.toptal.com/developers/gitignore?templates=archlinuxpackages

### ArchLinuxPackages ###
*.tar
*.tar.*
*.jar
*.exe
*.msi
*.zip
*.tgz
*.log
*.log.*
*.sig

pkg/
src/

# End of https://www.toptal.com/developers/gitignore/api/archlinuxpackages
"""

# The folders of packages that aren't published to the AUR
OUTSIDE_AUR = ("local", "overrides")

# The kinds of packages: published to the AUR, ours only, Arch Linux's packaging with changes of ours
AUR, LOCAL, OVERRIDES = "aur", "local", "overrides"
KINDS = (AUR, LOCAL, OVERRIDES)


def kind(folder: str) -> str:
    """A package's kind by its folder: the name of its parent (packages/<kind>/<name>), or before the
    registry's layout, local/ and overrides/ with the AUR's at the top level."""
    parts = Path(folder).parts
    if len(parts) >= 3 and parts[-2] in KINDS:
        return parts[-2]
    if len(parts) == 2 and parts[0] in (LOCAL, OVERRIDES):
        return parts[0]
    return AUR


def package_name(folder: str) -> str:
    """A package's name by its folder: the folder's own."""
    return Path(folder).name


class SelectionError(Exception):
    """A package argument that isn't a package, or not one the command takes."""


@dataclass(frozen=True)
class Checkout:
    """A checkout of this repository, and the directory a command was called from."""

    root: Path
    cwd: Path

    def config(self) -> registry.Config:
        """The checkout's pkgkiln.toml: the README's sections, the build groups, the plugins."""
        return registry.load(self.root)

    def layout(self) -> str | None:
        """The folder of the packages (packages/<kind>/<name>), None before the registry's layout."""
        packages = self.config().packages
        return packages if (self.root / packages).is_dir() else None

    def folder_for(self, of_kind: str, name: str) -> str:
        """Where a package of a kind goes."""
        if packages := self.layout():
            return f"{packages}/{of_kind}/{name}"
        return name if of_kind == AUR else f"{of_kind}/{name}"

    def candidates(self, name: str) -> list[str]:
        """The folders a package of a name can be in: in the registry's layout or before it."""
        packages = self.config().packages
        return [
            name,
            *(f"{packages}/{of_kind}/{name}" for of_kind in KINDS),
            *(f"{outside}/{name}" for outside in OUTSIDE_AUR),
        ]

    def package_of(self, path: str) -> str | None:
        """The folder of the package a file is in, by its path alone, so that it works for a removed
        package as well; None outside packages/<kind>/, and before it local/ and overrides/: at the top
        level, a path doesn't tell a package from another folder."""
        parts = Path(path).parts
        packages = Path(self.config().packages).parts
        depth = len(packages)
        if parts[:depth] == packages and len(parts) > depth + 2 and parts[depth] in KINDS:
            return "/".join(parts[: depth + 2])
        if len(parts) > 2 and parts[0] in OUTSIDE_AUR:
            return "/".join(parts[:2])
        return None

    def package_dirs(self) -> list[str]:
        """The folders of all packages, relative to the root, by kind: the AUR's, local, overrides."""
        dirs = sorted(p.parent.name for p in self.root.glob("*/PKGBUILD"))
        for outside in OUTSIDE_AUR:
            dirs += sorted(f"{outside}/{p.parent.name}" for p in self.root.glob(f"{outside}/*/PKGBUILD"))
        if packages := self.layout():
            for of_kind in KINDS:
                dirs += sorted(
                    f"{packages}/{of_kind}/{p.parent.name}"
                    for p in self.root.glob(f"{packages}/{of_kind}/*/PKGBUILD")
                )
        return sorted(dirs, key=lambda folder: KINDS.index(kind(folder)))

    def groups(self) -> dict[str, list[str]]:
        """The packages' groups (groups=() of their PKGBUILDs), each with the folders of its members:
        what build takes as a build group, and pacman -S as a group."""
        found: dict[str, list[str]] = {}
        for folder in self.package_dirs():
            path = self.root / folder / ".SRCINFO"
            if not path.is_file():
                continue
            for line in path.read_text().splitlines():
                key, _, value = line.strip().partition(" = ")
                if key == "groups" and folder not in found.setdefault(value, []):
                    found[value].append(folder)
        return found

    def package_dir(self, name: str) -> str | None:
        """The folder of a package given by folder or name, None if it isn't one."""
        name = name.rstrip("/")
        for candidate in self.candidates(name):
            if (self.root / candidate / "PKGBUILD").is_file():
                return candidate
        return None

    def select(self, names: Iterable[str], *, aur_only: bool = False) -> list[str]:
        """The folders of the packages given, or of all of them (with aur_only, the AUR's)."""
        names = list(names)
        if not names:
            dirs = self.package_dirs()
            return [d for d in dirs if kind(d) == AUR] if aur_only else dirs
        selected = []
        for name in names:
            folder = self.package_dir(name)
            if folder is None:
                raise SelectionError(f"Not a package: {name}")
            if aur_only and kind(folder) != AUR:
                raise SelectionError(
                    f"Not an AUR package: {folder} (local/ and overrides/ aren't published to the AUR)"
                )
            selected.append(folder)
        return selected
