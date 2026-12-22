"""The approvals of the AUR's packages in a repository's state: what there is to review of one, and
recording what was approved, for sync and for the AUR dependencies of build."""

import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pkgkiln import aurweb, build, commit, review
from pkgkiln import system as system_side
from pkgkiln.maintainers import names as maintainer_names
from pkgkiln.registries import Candidate


def maintainers(candidate: Candidate) -> list[str]:
    """The AUR's maintainer and co-maintainers of a package."""
    return maintainer_names(candidate.record)


def submitted(candidate: Candidate) -> str:
    """Who submitted a package to the AUR and when, for its review."""
    record = candidate.record
    if not record.get("FirstSubmitted"):
        return ""
    day = time.strftime("%Y-%m-%d", time.gmtime(record["FirstSubmitted"]))
    return f"submitted {day} by {record.get('Submitter') or 'someone whose account is gone'}"


def approved_before(reviewed: dict[str, Any] | None) -> review.Approval:
    """The approval a repository's state records for a package."""
    return review.Approval(reviewed["commit"], reviewed.get("patch", "")) if reviewed else review.Approval("")


def edit_changed(reviewed: dict[str, Any] | None, approval: review.Approval) -> bool:
    """Whether an approval has another edit than the repository's builds: than the approval before, or
    that one's wasn't built either."""
    before = reviewed or {}
    return approval.patch != before.get("patch", "") or bool(before.get("unbuilt"))


def drop_staged(repository: str, names: set[str]) -> None:
    """Delete the staged builds of packages approved differently now: at the same version, the build
    would take them for what it's to build."""
    folder = system_side.staging(repository)
    if not folder.is_dir():
        return
    names = names | {f"{name}-debug" for name in names}
    files = [path for name in sorted(names) for path in build.package_files(folder, name)]
    if files:
        subprocess.run(system_side.as_build_user(["rm", "-f", "--", *map(str, files)]), check=True)


def pending(
    candidate: Candidate, clone: Path, reviewed: dict[str, Any] | None, reason: str, again: bool = False
) -> review.Pending | None:
    """What there is to review of an AUR package, with what the review shows about it; None if its
    fetched commit is the approved one (unless again)."""
    item = review.pending(candidate.base, clone, reviewed, maintainers(candidate), again)
    if item:
        item.submitted = submitted(candidate)
        item.reason = reason
        item.version, item.flagged = candidate.version, aurweb.flagged(candidate.record)
    return item


def record(
    system: build.SystemRepo,
    packages: Mapping[str, Candidate],
    reviewed: Mapping[str, dict[str, Any]],
    approvals: Mapping[str, review.Approval],
) -> None:
    """Record approvals, by pkgbase, of a plan's packages in the repository's state (reviewed: what it
    has): they approve the AUR's commits, not that they build."""
    candidates = {candidate.base: candidate for candidate in packages.values()}
    newly = {
        base: {
            "commit": approval.commit,
            "maintainers": maintainers(candidates[base]),
            **({"patch": approval.patch} if approval.patch else {}),
            # Until the repository has it
            **({"unbuilt": True} if edit_changed(reviewed.get(base), approval) else {}),
        }
        for base, approval in approvals.items()
        # Approved again under other maintainers: those are the ones to compare with from now on
        if approved_before(reviewed.get(base)) != approval
        or reviewed[base].get("maintainers") != maintainers(candidates[base])
    }
    if not newly:
        return
    commit.commit(commit.Change(system.name, reviewed=newly), system)
    if system_side.system_repository(system.name):
        changed = {
            name
            for name, c in packages.items()
            if c.base in newly and approved_before(reviewed.get(c.base)) != approvals[c.base]
        }
        drop_staged(system.name, changed)
