"""The checkout and its packages: the AUR's at the top level, local/ and overrides/."""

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

    def package_dirs(self) -> list[str]:
        """The folders of all packages, relative to the root: the top level, local/, overrides/."""
        dirs = sorted(p.parent.name for p in self.root.glob("*/PKGBUILD"))
        for outside in OUTSIDE_AUR:
            dirs += sorted(f"{outside}/{p.parent.name}" for p in self.root.glob(f"{outside}/*/PKGBUILD"))
        return dirs

    def package_dir(self, name: str) -> str | None:
        """The folder of a package given by folder or name, None if it isn't one."""
        name = name.rstrip("/")
        for candidate in (name, *(f"{outside}/{name}" for outside in OUTSIDE_AUR)):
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
