"""The packages the unattended preparation (sync --prepare) failed to build, so that it doesn't build
the same thing again every six hours: it waits a day after the first failure, then longer, up to a
week, as what changed since may be what it needed (a dependency's update). Anything new about the
package itself, a commit, a version or another reason to build it, is tried at once, and a person's
sync always tries. Kept next to the staging folder, by the build user.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pkgkiln import system

LONGEST = 7


@dataclass(frozen=True)
class Failure:
    """A package's failed builds of one state: what was built (its key), how often, and the last time."""

    key: str
    times: int
    last: str

    @property
    def again(self) -> datetime:
        """When the preparation tries it again: after 1, 2, 4, then every 7 days."""
        return datetime.fromisoformat(self.last) + timedelta(days=min(2 ** (self.times - 1), LONGEST))


def file(repository: str) -> Path:
    return system.STAGING / f"{repository}.failures.json"


def load(repository: str) -> dict[str, Failure]:
    """The failures by pkgbase; none if there's no file, or not one of ours."""
    try:
        found = json.loads(file(repository).read_text())
        return {base: Failure(**entry) for base, entry in found.items()}
    except OSError, ValueError, TypeError, AttributeError:
        return {}


def save(repository: str, failures: Mapping[str, Failure]) -> None:
    path = file(repository)
    if not failures:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_name(f".{path.name}.new")
    temporary.write_text(json.dumps({b: asdict(f) for b, f in sorted(failures.items())}, indent=2) + "\n")
    temporary.chmod(0o644)
    temporary.replace(path)


def waiting(failures: Mapping[str, Failure], keys: Mapping[str, str], now: datetime) -> dict[str, Failure]:
    """Those of the packages to build, by their keys, that failed as they are and aren't due again yet."""
    return {
        base: failures[base]
        for base, key in keys.items()
        if base in failures and failures[base].key == key and now < failures[base].again
    }


def after(
    failures: Mapping[str, Failure], keys: Mapping[str, str], failed: Collection[str], now: datetime
) -> dict[str, Failure]:
    """The failures after a run that tried the packages of the keys: those that failed counted once
    more, or from one if they're another state now, and the ones that were built gone."""
    found = {base: failure for base, failure in failures.items() if base not in keys}
    for base in failed:
        before = failures.get(base)
        times = before.times + 1 if before and before.key == keys[base] else 1
        found[base] = Failure(keys[base], times, now.isoformat(timespec="seconds"))
    return found


def now() -> datetime:
    return datetime.now(UTC)
