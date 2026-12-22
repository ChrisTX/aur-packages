"""Plugins: what only some packages need, outside the general code (docs/design/library.md).

A plugin is a module of this package with a class Plugin, a subclass of Plugin below, whose hooks
the commands call; a registry enables plugins by name in pkgkiln.toml ([plugins] enabled). Every hook
does nothing by default, so a plugin only implements what it changes.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pkgkiln.build import Build
    from pkgkiln.repo import Checkout
    from pkgkiln.srcinfo import Srcinfo

Pins = list[tuple[str, str]]


class Plugin:
    """The hooks of a plugin, each a no-op here."""

    name = ""

    # Building (build.py)

    def prepare_build(self, checkout: Checkout, build: Build) -> None:
        """Adjust a build's settings before it starts: its aliases (dependencies redirected to other
        packages), the packages to preinstall into each chroot, defaults a target needs. Raises
        build.BuildError for settings that contradict each other."""

    def check_build(self, checkout: Checkout, build: Build, packages: Sequence[str], carch: str) -> None:
        """Refuse a build of packages (folders) for a CARCH that can't work, with build.BuildError."""

    # The variables of a PKGBUILD whose version is a choice, not something to update (updates.py)
    chosen_versions: frozenset[str] = frozenset()

    # Pins (pins.py): each returns the pins it determines, empty where it has nothing to say

    def configured_pins(self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any]) -> Pins:
        """A package's _commit as its entry of pins.toml says, before the general lookups."""
        return []

    def fallback_pins(self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any]) -> Pins:
        """A package's _commit where no general lookup applies (not a pkgver like git describe's)."""
        return []

    def secondary_pins(self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any], commit: str) -> Pins:
        """Pins that follow from the version and its commit, besides the general ones."""
        return []

    def release_pins(self, checkout: Checkout, setting: dict[str, Any]) -> Pins:
        """Pins that follow another package's version rather than the package's own."""
        return []


def load(name: str) -> Plugin:
    """The plugin of a name, a module of this package."""
    try:
        module = importlib.import_module(f"{__name__}.{name}")
    except ModuleNotFoundError as error:
        raise ValueError(f"pkgkiln.toml: no plugin {name}") from error
    plugin = module.Plugin()
    if not isinstance(plugin, Plugin):
        raise TypeError(f"{name}: its Plugin isn't a plugin")
    return plugin


def enabled(checkout: Checkout) -> list[Plugin]:
    """The plugins the checkout's pkgkiln.toml enables, in its order."""
    return [load(name) for name in checkout.config().plugins]


def is_enabled(checkout: Checkout, name: str) -> bool:
    """Whether the checkout's pkgkiln.toml enables a plugin."""
    return name in checkout.config().plugins
