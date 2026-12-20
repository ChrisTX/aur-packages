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

from aur_packages.unneeded import Entry, unneeded


def state_dir(repository: str) -> Path:
    """The folder of a repository's state, by its name."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "pkgkiln" / "repos" / repository


@dataclass
class RepoState:
    """A repository's state: its explicit packages, and the reviewed commits and VCS revisions."""

    path: Path
    explicit: set[str] = field(default_factory=set)
    reviewed: dict[str, str] = field(default_factory=dict)
    vcs: dict[str, dict[str, str]] = field(default_factory=dict)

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
            reviewed=dict(data.get("reviewed", {})),
            vcs={base: dict(sources) for base, sources in data.get("vcs", {}).items()},
        )

    @property
    def exists(self) -> bool:
        """Whether the repository has a state yet, an explicit list in particular."""
        return self.path.exists()

    def save(self) -> None:
        """Replace the state file in one step."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"explicit": sorted(self.explicit), "reviewed": self.reviewed, "vcs": self.vcs}
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, prefix=".state.", delete=False) as file:
            file.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
        os.replace(file.name, self.path)

    def mark_explicit(self, names: Iterable[str]) -> None:
        """Mark packages as asked for (pacman -D --asexplicit)."""
        self.explicit |= set(names)

    def mark_dependency(self, names: Iterable[str]) -> None:
        """Mark packages as only needed by others (pacman -D --asdeps)."""
        self.explicit -= set(names)

    def unneeded(self, entries: dict[str, Entry]) -> list[str]:
        """The packages of the database nothing explicit needs: what autoremove takes out."""
        return unneeded(entries, self.explicit)

    def forget_missing(self, entries: dict[str, Entry]) -> list[str]:
        """Drop the explicit marks of packages the database no longer has; the names dropped."""
        missing = sorted(self.explicit - set(entries))
        self.explicit -= set(missing)
        return missing
