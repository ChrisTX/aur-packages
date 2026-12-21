"""The registry's configuration, pkgkiln.toml at its root: what the tooling would hard-code otherwise.

The registry's name and remote, the README's sections, the build groups and the plugins it enables;
a registry without the file is called ours, has no remote and one section, Other, and neither groups
nor plugins.
"""

import functools
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE = "pkgkiln.toml"


@dataclass(frozen=True)
class Config:
    """The settings of pkgkiln.toml."""

    # The registry's name, and the remote the build user's clone of it is fetched from, for a
    # repository that belongs to root (system.registry_clone)
    name: str = "ours"
    remote: str = ""
    # The folder of the packages, a subfolder per kind: aur, local, overrides (repo.KINDS)
    packages: str = "packages"
    sections: tuple[str, ...] = ("Other",)
    groups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    plugins: tuple[str, ...] = ()
    # By package: the build dependencies a rebuild leaves out, as they never reach its output
    rebuild_ignore: dict[str, tuple[str, ...]] = field(default_factory=dict)


def strings(value: Any, where: str) -> tuple[str, ...]:
    """A list of strings of the file, or an error that names where."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{FILE}: {where} isn't a list of strings")
    return tuple(value)


def load(root: Path) -> Config:
    """The configuration of the registry at root, read again once the file changes."""
    path = root / FILE
    return parse(path, path.stat().st_mtime_ns) if path.is_file() else Config()


@functools.cache
def parse(path: Path, _mtime: int) -> Config:
    """The configuration of a pkgkiln.toml, by its modification time."""
    data = tomllib.loads(path.read_text())
    readme = data.get("readme", {})
    groups = data.get("build", {}).get("groups", {})
    registry = data.get("registry", {})
    return Config(
        name=str(registry.get("name", Config.name)),
        remote=str(registry.get("remote", "")),
        packages=str(registry.get("packages", Config.packages)),
        sections=strings(readme["sections"], "readme.sections") if "sections" in readme else Config.sections,
        groups={name: strings(value, f"build.groups.{name}") for name, value in groups.items()},
        plugins=strings(data.get("plugins", {}).get("enabled", []), "plugins.enabled"),
        rebuild_ignore={
            name: strings(value, f"rebuild.ignore.{name}")
            for name, value in data.get("rebuild", {}).get("ignore", {}).items()
        },
    )
