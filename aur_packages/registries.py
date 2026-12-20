"""Registries: where PKGBUILDs come from, in order of precedence (docs/design/library.md, step 4).

A local registry is a checkout of PKGBUILDs (this repository's layout: the top level, local/,
overrides/), the AUR the last registry. A name resolves to the first registry that has a package of
it, so a local registry shadows the AUR without ignore lists; a name no registry has a package of can
still be provided by one (provides), which lookups by provider find.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aur_packages import aurweb
from aur_packages.repo import Checkout
from aur_packages.srcinfo import Srcinfo

DEPENDENCY_KINDS = ("depends", "makedepends", "checkdepends")


@dataclass(frozen=True)
class Candidate:
    """A package a registry has: its version, pkgbase, what it provides and depends on, and where
    its PKGBUILD is (a folder of a local registry, None for the AUR's)."""

    name: str
    version: str
    base: str
    registry: str
    description: str = ""
    provides: tuple[str, ...] = ()
    depends: tuple[str, ...] = ()
    makedepends: tuple[str, ...] = ()
    checkdepends: tuple[str, ...] = ()
    optdepends: tuple[str, ...] = ()
    folder: Path | None = None
    record: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def dependencies(self) -> tuple[str, ...]:
        """What it needs to run or to build: depends, makedepends, checkdepends."""
        return (*self.depends, *self.makedepends, *self.checkdepends)


def carch() -> str:
    """The host's architecture, for the arch-specific fields of a .SRCINFO (depends_x86_64)."""
    return os.uname().machine


def package_fields(srcinfo: Srcinfo, name: str, key: str) -> list[str]:
    """A field of a package of a .SRCINFO, as makepkg reads it: the package's own values over the
    pkgbase's, and the host's arch-specific ones (key_<carch>) added."""
    package = srcinfo.packages.get(name, {})
    values = []
    for field_name in (key, f"{key}_{carch()}"):
        values += package[field_name] if field_name in package else srcinfo.base.get(field_name, [])
    return values


def bare(dependency: str) -> str:
    """A dependency's name, without its version constraint or description."""
    for separator in ("<", ">", "=", ":"):
        dependency = dependency.split(separator, 1)[0]
    return dependency.strip()


class Registry:
    """A source of PKGBUILDs."""

    name = ""

    def lookup(self, names: Iterable[str]) -> dict[str, Candidate]:
        """The packages of names the registry has, by name."""
        raise NotImplementedError

    def providers(self, name: str) -> list[Candidate]:
        """The packages that provide a name (by their provides), not those named so."""
        return []


class LocalRegistry(Registry):
    """A checkout of PKGBUILDs: every package of its .SRCINFO files, read once."""

    def __init__(self, name: str, checkout: Checkout) -> None:
        self.name = name
        self.checkout = checkout
        self._index: dict[str, Candidate] | None = None

    def index(self) -> dict[str, Candidate]:
        if self._index is None:
            self._index = {}
            for folder in self.checkout.package_dirs():
                path = self.checkout.root / folder
                srcinfo = Srcinfo.load(path)
                for pkgname in srcinfo.packages:
                    self._index[pkgname] = Candidate(
                        name=pkgname,
                        version=srcinfo.version(),
                        base=srcinfo.pkgbase,
                        registry=self.name,
                        description=(package_fields(srcinfo, pkgname, "pkgdesc") or [""])[0],
                        provides=tuple(package_fields(srcinfo, pkgname, "provides")),
                        depends=tuple(package_fields(srcinfo, pkgname, "depends")),
                        makedepends=tuple(srcinfo.base.get("makedepends", [])),
                        checkdepends=tuple(srcinfo.base.get("checkdepends", [])),
                        optdepends=tuple(package_fields(srcinfo, pkgname, "optdepends")),
                        folder=path,
                    )
        return self._index

    def lookup(self, names: Iterable[str]) -> dict[str, Candidate]:
        index = self.index()
        return {name: index[name] for name in names if name in index}

    def providers(self, name: str) -> list[Candidate]:
        return [
            c for c in self.index().values() if any(bare(p) == name for p in c.provides) and c.name != name
        ]


class AurRegistry(Registry):
    """The AUR, through its RPC, with what it answered kept for the run."""

    name = "aur"

    def __init__(self) -> None:
        self._known: dict[str, Candidate | None] = {}

    @staticmethod
    def candidate(record: dict[str, Any]) -> Candidate:
        return Candidate(
            name=record["Name"],
            version=record["Version"],
            base=record["PackageBase"],
            registry="aur",
            description=record.get("Description") or "",
            provides=tuple(record.get("Provides", [])),
            depends=tuple(record.get("Depends", [])),
            makedepends=tuple(record.get("MakeDepends", [])),
            checkdepends=tuple(record.get("CheckDepends", [])),
            optdepends=tuple(record.get("OptDepends", [])),
            record=record,
        )

    def lookup(self, names: Iterable[str]) -> dict[str, Candidate]:
        missing = [name for name in names if name not in self._known]
        if missing:
            found = aurweb.info(missing)
            for name in missing:
                self._known[name] = self.candidate(found[name]) if name in found else None
        return {name: c for name in names if (c := self._known.get(name)) is not None}

    def providers(self, name: str) -> list[Candidate]:
        return [self.candidate(r) for r in aurweb.search(name, by="provides") if r["Name"] != name]


@dataclass
class Registries:
    """The registries in their order: local ones first, the AUR last."""

    registries: Sequence[Registry]

    @classmethod
    def default(cls, checkout: Checkout) -> Registries:
        """This checkout as the local registry, then the AUR."""
        return cls([LocalRegistry("ours", checkout), AurRegistry()])

    def lookup(self, names: Iterable[str]) -> dict[str, Candidate]:
        """The package of each name from the first registry that has one; names none has are left out."""
        wanted = list(dict.fromkeys(names))
        found: dict[str, Candidate] = {}
        for registry in self.registries:
            rest = [name for name in wanted if name not in found]
            if not rest:
                break
            found.update(registry.lookup(rest))
        return found

    def local_packages(self) -> list[Candidate]:
        """Every package of the local registries (the AUR can't be listed so)."""
        return [c for r in self.registries if isinstance(r, LocalRegistry) for c in r.index().values()]

    def providers(self, name: str) -> list[Candidate]:
        """The packages that provide a name, from the first registry that has any."""
        for registry in self.registries:
            if found := registry.providers(name):
                return found
        return []
