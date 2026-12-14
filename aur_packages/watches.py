"""Watches: notes for the tray once something the packages wait for exists, as watches.toml says.

Each watch names a package of Arch Linux's repositories (archpkg), the package of ours it concerns
(folder) and what to do then (note). The daily check (updates --state) looks them up on
archlinux.org, the testing repositories included, and a watch whose package exists becomes a note,
with its versions and repositories, which the tray shows until it's dismissed.
"""

import tomllib
import urllib.parse
from pathlib import Path
from typing import Any

from aur_packages.web import request_json

FIELDS = ("archpkg", "folder", "note")


def load(root: Path) -> dict[str, dict[str, str]]:
    """The watches of watches.toml, by name; a watch without one of its fields is an error."""
    path = root / "watches.toml"
    config: dict[str, Any] = tomllib.loads(path.read_text()) if path.exists() else {}
    for name, watch in config.items():
        missing = [field for field in FIELDS if not isinstance(watch, dict) or not watch.get(field)]
        if missing:
            raise ValueError(f"watches.toml: [{name}] lacks {', '.join(missing)}")
    return config


def arch_package(name: str) -> list[tuple[str, str]] | None:
    """The repositories and versions of a package of Arch Linux, testing included: empty if it has
    none, None if archlinux.org couldn't be asked."""
    found = request_json(f"https://archlinux.org/packages/search/json/?name={urllib.parse.quote(name)}")
    if not isinstance(found, dict) or not isinstance(found.get("results"), list):
        return None
    return sorted(
        {
            (str(result.get("repo")), f"{result.get('pkgver')}-{result.get('pkgrel')}")
            for result in found["results"]
            if isinstance(result, dict) and result.get("pkgname") == name
        }
    )


def notes(root: Path) -> list[dict[str, str]] | None:
    """The notes of the watches whose package exists, in the shape of the upstream notes (folder,
    reference, url, message); None if a lookup failed, so that the last check's notes stay."""
    found = []
    for watch in load(root).values():
        package = watch["archpkg"]
        where = arch_package(package)
        if where is None:
            return None
        if where:
            versions = ", ".join(f"{version} in {repo}" for repo, version in where)
            found.append(
                {
                    "folder": watch["folder"],
                    "reference": f"archpkg {package}",
                    "url": f"https://archlinux.org/packages/?name={urllib.parse.quote(package)}",
                    "message": f"{watch['note']} ({versions})",
                }
            )
    return found
