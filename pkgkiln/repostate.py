"""The state of a repository that its database doesn't hold (docs/design/library.md, step 3).

Kept by the repository's owner, outside the repository's folder, which is often served over HTTP as
it is: $XDG_STATE_HOME/pkgkiln/repos/<name>/state.json. Holds the explicit packages, the ones asked
for, like pacman's install reason; what they need, to run or to build, is needed with them, and the
rest can go (autoremove). It also has room for the reviewed commits and the revisions of VCS
sources, which sync records (step 5).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pkgkiln.system import SYSTEM_STATE
from pkgkiln.unneeded import Entry, unneeded


def state_dir(repository: str) -> Path:
    """The folder of a repository's state, by its name: the system's once it has one, else that of
    the repository's owning user, as before the repositories belonged to root."""
    system = SYSTEM_STATE / repository
    if system.is_dir():
        return system
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "pkgkiln" / "repos" / repository


@dataclass
class RepoState:
    """A repository's state: its explicit packages, and the reviewed commits and VCS revisions."""

    path: Path
    explicit: set[str] = field(default_factory=set)
    # By pkgbase: the commit reviewed last, and the AUR's maintainers then (review)
    reviewed: dict[str, dict[str, Any]] = field(default_factory=dict)
    vcs: dict[str, dict[str, str]] = field(default_factory=dict)
    # Served to other machines (repo publish): its URL and the grace period, in hours, before the
    # files of removed or replaced packages go, as clients use the database they synced last
    publish: dict[str, Any] = field(default_factory=dict)
    # The files the database stopped listing, with when, for the grace period
    unlisted: dict[str, float] = field(default_factory=dict)
    # The fingerprint of the repository's own key, which signs the database (repo init)
    key: str = ""
    # The fingerprints of the people whose packages it takes (repo signers)
    signers: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, repository: str) -> RepoState:
        """The state of a repository, empty if it has none yet."""
        path = state_dir(repository) / "state.json"
        if not path.exists():
            return cls(path)
        data: dict[str, Any] = json.loads(path.read_text())
        return cls(
            path,
            explicit=set(data.get("explicit", [])),
            reviewed={base: dict(entry) for base, entry in data.get("reviewed", {}).items()},
            vcs={base: dict(sources) for base, sources in data.get("vcs", {}).items()},
            publish=dict(data.get("publish", {})),
            unlisted={name: float(when) for name, when in data.get("unlisted", {}).items()},
            key=str(data.get("key", "")),
            signers=list(data.get("signers", [])),
        )

    @property
    def exists(self) -> bool:
        """Whether the repository has a state yet, an explicit list in particular."""
        return self.path.exists()

    def save(self) -> None:
        """Replace the state file in one step."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "explicit": sorted(self.explicit),
            "reviewed": self.reviewed,
            "vcs": self.vcs,
            "publish": self.publish,
            "unlisted": self.unlisted,
            "key": self.key,
            "signers": self.signers,
        }
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, prefix=".state.", delete=False) as file:
            file.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
        # Readable by everyone, a root-owned repository's too: nothing in it is secret, and the tray
        # and the plans of sync read it as the person running them
        os.chmod(file.name, 0o644)
        os.replace(file.name, self.path)

    @property
    def keyring(self) -> Path:
        """The repository's keyring: its own key and its signers' public keys (repokeys)."""
        return self.path.parent / "keyring"

    @property
    def public_keys(self) -> Path:
        """The public keys its clients need, readable by everyone (repo signers export)."""
        return self.path.parent / "keys.asc"

    @property
    def published(self) -> bool:
        """Whether the repository is served to other machines (repo publish)."""
        return bool(self.publish.get("url"))

    @property
    def grace(self) -> float:
        """The grace period of a served repository, in seconds (default a day), none otherwise."""
        return float(self.publish.get("grace", 24)) * 3600 if self.published else 0.0

    def mark_explicit(self, names: Iterable[str]) -> None:
        """Mark packages as asked for (pacman -D --asexplicit)."""
        self.explicit |= set(names)

    def mark_dependency(self, names: Iterable[str]) -> None:
        """Mark packages as only needed by others (pacman -D --asdeps)."""
        self.explicit -= set(names)

    def unneeded(self, entries: dict[str, Entry], installed: Iterable[str] = ()) -> list[str]:
        """The packages of the database nothing explicit needs, nor what's installed on this host:
        what autoremove takes out."""
        return unneeded(entries, self.explicit | set(installed))

    def forget_missing(self, entries: dict[str, Entry]) -> list[str]:
        """Drop the explicit marks of packages the database no longer has; the names dropped."""
        missing = sorted(self.explicit - set(entries))
        self.explicit -= set(missing)
        return missing
