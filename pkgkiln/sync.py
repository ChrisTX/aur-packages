"""sync: upgrading the system's aurutils repository from the registries in one run
(docs/design/library.md, step 5).

The packages of the repository (or those named, which become explicit) that a registry has in a
newer version, the VCS packages whose remote has moved on, and what the resolver adds that the
repository lacks, in one queue in build order: ours and the AUR's alike. The AUR's are fetched and
reviewed first, all of them before anything is built; one turned down is left out with what needs
it. The approvals are recorded in the repository's state once the review ends, however it does: they
approve what the AUR's repository has, whether the build then succeeds or not. Then the reviewed
commits are checked out and everything is built and added, and the VCS revisions of what was added
are recorded, also when another package fails.
"""

import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pkgkiln import (
    approvals,
    aurweb,
    build,
    commit,
    failures,
    network,
    overrides,
    pins,
    rebuild,
    reinstall,
    repodb,
    resolve,
    review,
    syncdb,
    updates,
    vcs,
    workcopy,
)
from pkgkiln import system as system_side
from pkgkiln.approvals import approved_before, drop_staged, edit_changed, maintainers
from pkgkiln.lookup import fetch
from pkgkiln.registries import AurRegistry, Candidate, LocalRegistry, Registries
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState, state_dir
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.status import plural
from pkgkiln.unneeded import Entry, parse_desc, read_database

# The reason of a package only named to review it again (--review)
REVIEW_AGAIN = "reviewed again"


@dataclass
class SyncPlan:
    """What a sync builds: the pkgbases in build order with why, and what it can't."""

    order: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    packages: dict[str, Candidate] = field(default_factory=dict)
    missing: dict[str, list[str]] = field(default_factory=dict)
    gone: list[str] = field(default_factory=list)
    moved: dict[str, vcs.Moved] = field(default_factory=dict)

    def representative(self, base: str) -> Candidate:
        return next(c for c in self.packages.values() if c.base == base)


def added_bases(before: dict[str, Entry], after: dict[str, Entry]) -> set[str]:
    """The pkgbases a build added to the repository: a package new or in another version, or the
    same version built again (a VCS package's rebuild at an unchanged pkgver)."""
    return {
        entry.base
        for name, entry in after.items()
        if name not in before
        or (entry.version, entry.builddate) != (before[name].version, before[name].builddate)
    }


def repository_names(entries: dict[str, Entry]) -> list[str]:
    """The packages of the repository a sync looks at: not the debug packages, which come with theirs."""
    return sorted(name for name, entry in entries.items() if not entry.debug)


def newer_in_registry(candidate: Candidate, entry: Entry | None) -> bool:
    """Whether a registry has a package in a newer version than the repository (or the repository
    lacks it)."""
    return entry is None or resolve.vercmp(candidate.version, entry.version) > 0


def srcinfo_of(candidate: Candidate, clone_of: Callable[[str], Path]) -> Srcinfo:
    """A package's .SRCINFO: from its folder, or the AUR's from its clone at the fetched commit."""
    if candidate.folder is not None:
        return Srcinfo.load(candidate.folder)
    clone = clone_of(candidate.base)
    head = review.fetched_head(clone)
    text = subprocess.run(
        system_side.git(clone, "show", f"{head}:.SRCINFO"), capture_output=True, text=True, check=True
    ).stdout
    return Srcinfo.parse(text)


def plan(
    entries: dict[str, Entry],
    state: RepoState,
    chain: Registries,
    system: resolve.SystemSatisfier,
    requested: Sequence[str] = (),
    clone_of: Callable[[str], Path] = lambda base: fetch(base, mirror=False),
    remote: Callable[[vcs.VcsSource], str | None] = vcs.remote_revision,
    rebuilds: Mapping[str, str] | None = None,
    progress: Callable[[str], None] = lambda message: None,
    again: bool = False,
) -> SyncPlan:
    """What a sync builds: the requested packages, else every package of the repository, where a
    registry has a newer version or a VCS package's remote has moved on, with what the repository
    lacks of what they need; and the rebuilds (rebuild.due), with what takes in a package this run
    builds again (powershell after a new dotnet-markdig). With again, the requested packages are in it
    anyway, to review them again."""
    result = SyncPlan()
    names = list(requested) or repository_names(entries)
    progress(f"Looking up {plural(len(names), 'package')} in the registries")
    found = chain.lookup(names)
    result.gone = sorted(name for name in names if name not in found)
    for name, candidate in found.items():
        if name not in entries:
            result.reasons[candidate.base] = "new"
        elif newer_in_registry(candidate, entries[name]):
            result.reasons[candidate.base] = f"{entries[name].version} -> {candidate.version}"
    # VCS packages whose remote has moved on (their .SRCINFO, of the AUR's from their clones)
    vcs_candidates = {c.base: c for c in found.values() if c.base.endswith(vcs.SUFFIXES)}
    from_aur = sum(1 for c in vcs_candidates.values() if c.folder is None)
    if from_aur:
        progress(f"Fetching the AUR's clones of {plural(from_aur, 'VCS package')}")
    srcinfos = {base: srcinfo_of(c, clone_of) for base, c in vcs_candidates.items()}
    if srcinfos:
        progress(f"Asking the remotes of {plural(len(srcinfos), 'VCS package')} for new commits")
    for item in vcs.moved(srcinfos, state.vcs, remote):
        result.moved[item.base] = item
        result.reasons.setdefault(item.base, f"new commits ({item.remote[:12]})")
    if rebuilds is not None:
        bases = {c.base for c in found.values()}
        for base, reason in rebuilds.items():
            if base in bases:
                result.reasons.setdefault(base, f"rebuild: {reason}")
        # What takes in a package this run builds in a new version (powershell after a new
        # dotnet-markdig); a rebuild at the same version changes nothing for what only runs it
        providers = {rebuild.bare(item): n for n, e in entries.items() for item in e.provides}
        providers.update({n: n for n in entries})
        upgraded = {base for base, reason in result.reasons.items() if not reason.startswith("rebuild:")}
        for entry in entries.values():
            if entry.base in result.reasons or entry.base not in bases:
                continue
            taken = [d for d in rebuild.needed(entry, entries, providers) if entries[d].base in upgraded]
            if taken:
                result.reasons[entry.base] = f"rebuild: takes in {taken[0]}, which this run upgrades"
    for base in {c.base for c in found.values()}:
        # At the same version, nothing else would tell that a failed or interrupted run left it
        if state.reviewed.get(base, {}).get("unbuilt"):
            result.reasons.setdefault(base, "your edit isn't built yet")
    if again:
        for candidate in found.values():
            result.reasons.setdefault(candidate.base, REVIEW_AGAIN)
    targets = [c.name for c in found.values() if c.base in result.reasons]
    if not targets:
        return result
    resolved = resolve.resolve(
        targets,
        chain,
        system,
        repository=set(entries),
        current=lambda candidate: not newer_in_registry(candidate, entries.get(candidate.name)),
    )
    result.missing = resolved.missing
    for base in resolved.order:
        candidates = [c for c in resolved.packages.values() if c.base == base]
        # A dependency the repository lacks, or has older than the registry's
        newer = [c for c in candidates if newer_in_registry(c, entries.get(c.name))]
        if base not in result.reasons and newer:
            had = entries.get(newer[0].name)
            change = f"{had.version} -> {newer[0].version}" if had else "not in the repository"
            result.reasons[base] = f"{resolved.why(base)}; {change}"
        if base in result.reasons:
            result.order.append(base)
            result.packages.update({c.name: c for c in candidates})
    return result


def build_key(candidate: Candidate, approved: review.Approval | None, reason: str) -> str:
    """What a build of a package would be of: its commit in the registry, or the approved one of the
    AUR's with its edit, and why it's built, which has a new version or a VCS's new commit."""
    if candidate.folder is None:
        patch = hashlib.sha256((approved.patch or "").encode()).hexdigest() if approved else ""
        return f"{approved.commit if approved else ''} {patch[:12]} {reason}"
    folder = candidate.folder
    tree = subprocess.run(
        system_side.git(folder, "rev-parse", "HEAD:./"), capture_output=True, text=True, check=True
    ).stdout.strip()
    return f"{tree} {reason}"


def write_summary(repository: str, result: SyncPlan, waiting: Sequence[str], status: int) -> Path:
    """What the preparation left for a person (the tray shows it): the package files ready in the
    staging folder, the packages waiting for a review, the reasons, and whether the build failed."""
    staged = system_side.staging(repository)
    summary = {
        "time": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "ready": [path.name for path in build.newest_builds(build.package_files(staged))]
        if staged.is_dir()
        else [],
        "waiting": sorted(waiting),
        "planned": {base: result.reasons[base] for base in result.order},
        # A lost network isn't a failure: the preparation tries again
        "failed": status not in (0, network.TRY_AGAIN),
        # Which ones, also while the preparation leaves them for later
        "failures": {
            base: {"times": failure.times, "again": failure.again.isoformat(timespec="seconds")}
            for base, failure in failures.load(repository).items()
            if base in result.order
        },
    }
    path = system_side.summary_file(repository)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.new")
    temporary.write_text(json.dumps(summary, indent=2) + "\n")
    temporary.chmod(0o644)
    temporary.replace(path)
    return path


def without(result: SyncPlan, left_out: set[str]) -> set[str]:
    """The pkgbases left out with those left out: what needs them, to run or to build, as well."""
    out = set(left_out)
    changed = True
    while changed:
        changed = False
        for base in result.order:
            if base in out:
                continue
            needs = [d for c in result.packages.values() if c.base == base for d in c.dependencies]
            if any(
                resolve.candidate_satisfies(other, d)
                for d in needs
                for other in result.packages.values()
                if other.base in out
            ):
                out.add(base)
                changed = True
    return out


def our_folders(checkout: Checkout, entries: dict[str, Entry]) -> list[str]:
    """The folders of our packages the repository has, with an update check (.nvchecker.toml)."""
    names = set(entries)
    found = []
    for folder in checkout.package_dirs():
        srcinfo = Srcinfo.load(checkout.root / folder)
        if names & set(srcinfo.packages) and (checkout.root / folder / ".nvchecker.toml").exists():
            found.append(folder)
    return found


def upgrades_dir() -> Path:
    """The worktree sync --upgrade upgrades in: a cache, dropped after the run."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "pkgkiln" / "upgrades"


def remove_worktree(checkout: Checkout, folder: Path) -> None:
    """Remove a worktree of the checkout, and whatever is left of its folder."""
    subprocess.run(
        ["git", "-C", str(checkout.root), "worktree", "remove", "--force", str(folder)],
        capture_output=True,
        check=False,
    )
    subprocess.run(["git", "-C", str(checkout.root), "worktree", "prune"], capture_output=True, check=False)
    if folder.exists():
        shutil.rmtree(folder)


def upgrade_in_worktree(checkout: Checkout, folders: Sequence[str]) -> tuple[Checkout, list[str]]:
    """Upgrade the outdated packages of folders in a fresh worktree of the checkout (pins.run_upgrade:
    the new pkgver, pins, checksums, .SRCINFO); the worktree, and the folders it changed."""
    folder = upgrades_dir()
    remove_worktree(checkout, folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(checkout.root), "worktree", "add", "--quiet", "--detach", str(folder), "HEAD"],
        check=True,
    )
    worktree = Checkout(folder, folder)
    pins.run_upgrade(worktree, folders)
    changed = subprocess.run(
        ["git", "-C", str(folder), "diff", "--name-only"], capture_output=True, text=True, check=True
    ).stdout
    upgraded = sorted(
        {
            candidate
            for path in changed.splitlines()
            for candidate in folders
            if path.startswith(f"{candidate}/")
        }
    )
    return worktree, upgraded


def write_patches(worktree: Checkout, folders: Sequence[str], repository: str) -> list[Path]:
    """Keep each upgraded package's change as a patch in the repository's state folder, for its
    maintainer to apply in their checkout (git apply, then a commit: the prepare-commit-msg hook writes
    its upgpkg: summary)."""
    target = state_dir(repository) / "patches"
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for folder in folders:
        srcinfo = Srcinfo.load(worktree.root / folder)
        diff = subprocess.run(
            ["git", "-C", str(worktree.root), "diff", "--binary", "--", folder],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        path = target / f"{srcinfo.pkgbase}-{srcinfo.version()}.patch"
        path.write_text(diff)
        written.append(path)
    return written


def reviewable(requested: Sequence[str], entries: dict[str, Entry], chain: Registries) -> str:
    """Why sync --review can't review the packages named, empty if it can."""
    if not requested:
        return "sync --review needs the packages to review again"
    if absent := [name for name in requested if name not in entries]:
        return f"Not in the repository, sync adds and reviews them: {' '.join(absent)}"
    found = chain.lookup(list(requested))
    if ours := [name for name, candidate in found.items() if candidate.folder is not None]:
        return f"Ours, not the AUR's, to change in your checkout: {' '.join(ours)}"
    return ""


def unchanged(
    result: SyncPlan, approved: Mapping[str, review.Approval], reviewed: Mapping[str, dict[str, Any]]
) -> set[str]:
    """The packages only reviewed again whose edit is what it was: there is nothing to build."""
    return {
        base
        for base in result.order
        if result.reasons[base] == REVIEW_AGAIN
        and (base not in approved or not edit_changed(reviewed.get(base), approved[base]))
    }


def outdated_builds(
    repository: str, entries: Mapping[str, Entry], satisfier: resolve.SystemSatisfier, chain: Registries
) -> list[str]:
    """The staged packages that Arch Linux's repositories have moved past since they were built (a
    soname, a version): waiting at the same version, they would pass for the rebuild still due."""
    folder = system_side.staging(repository)
    if not folder.is_dir():
        return []
    staged = {
        entry.name: entry
        for path in build.newest_builds(build.package_files(folder))
        for entry in [parse_desc(repodb.from_file(path).desc_text())]
    }
    together = {**entries, **staged}
    stuck = rebuild.stuck(rebuild.unmet(together, satisfier), chain)
    found = rebuild.broken(together, satisfier, without=stuck)
    return sorted(name for name, entry in staged.items() if entry.base in found)


def step(message: str) -> None:
    """A step of sync's start, which takes a while without output otherwise, in pacman's style."""
    print(f":: {message}…", file=sys.stderr, flush=True)


def unnamed_rebuilds(due: Mapping[str, str], reasons: Mapping[str, str]) -> str | None:
    """What to say about the rebuilds due that a run for the packages named leaves out: an upgrade of
    the system takes in all of Arch's packages, whatever was named."""
    others = [f"{base} ({why})" for base, why in sorted(due.items()) if base not in reasons]
    if not others:
        return None
    return (
        "warning: due for a rebuild as well, but not named, so left out (sync or up without names builds "
        f"them): {', '.join(others)}"
    )


def run_sync(
    checkout: Checkout,
    requested: Sequence[str],
    settings: build.Build,
    no_review: bool = False,
    vcs_record: bool = False,
    upgrade: bool = False,
    rebuilds: bool = True,
    prepare: bool = False,
    again: bool = False,
    installs: bool = False,
) -> int:
    """Upgrade the system's aurutils repository: plan, fetch and review, build and add, record. With
    prepare, the build user's unattended part: build what needs no review into the staging folder,
    sign and add nothing, and write the summary (docs/design/library.md, Preparing and publishing).
    With again, review the AUR packages requested once more, and build those whose edit changed.
    With installs, the caller installs the packages after it (up)."""
    if again and (no_review or prepare or vcs_record or upgrade or not review.interactive()):
        print(
            "sync --review asks about the packages named, on a terminal, without --no-review, --prepare, "
            "--vcs-record or --upgrade",
            file=sys.stderr,
        )
        return 2
    system = build.SystemRepo.find()
    entries = read_database(system.db)
    state = RepoState.load(system.name)
    if prepare and not (system_side.system_repository(system.name) and system_side.running_as_build_user()):
        print(
            "sync --prepare runs as the build user, for a repository that belongs to root (its timer, "
            "pkgkiln-prepare@.timer)",
            file=sys.stderr,
        )
        return 2
    # A repository that belongs to root is planned and built from the build user's clone of the
    # registry, so the plan sees what the build does
    build_user = system_side.system_repository(system.name)
    if build_user:
        if upgrade:
            print("sync --upgrade works in your checkout, which the build user can't read", file=sys.stderr)
            return 2
        config = checkout.config()
        step(f"Updating the build user's clone of the registry ({config.remote})")
        try:
            registry = system_side.registry_clone(config.name, config.remote)
        except (RuntimeError, subprocess.CalledProcessError) as error:
            print(error, file=sys.stderr)
            return 1
        checkout = Checkout(registry, registry)
    chain = Registries.default(checkout)
    # Upstream releases (--upgrade): ours with a newer upstream version, upgraded in a worktree
    worktree: Checkout = checkout
    upgraded: list[str] = []
    if upgrade and settings.dry_run:
        checks = updates.versions(checkout, our_folders(checkout, entries))
        for check in checks if isinstance(checks, list) else []:
            for other in check.get("others", []):
                print(
                    f"upstream: {check['pkgbase']} {other['variable']} "
                    f"{other['local_version']} -> {other['upstream_version']}"
                )
            if check["out_of_date"]:
                print(f"upstream: {check['pkgbase']} {check['local_version']} -> {check['upstream_version']}")
    elif upgrade:
        worktree, upgraded = upgrade_in_worktree(checkout, our_folders(checkout, entries))
        chain = Registries([LocalRegistry("ours", worktree), AurRegistry()])
    mirror = os.environ.get("AUR_FETCH_USE_MIRROR", "0") not in ("", "0")
    clones: dict[str, Path] = {}
    # A repository that belongs to root has the build user fetch and check out the AUR's clones

    def clone_of(base: str) -> Path:
        if base not in clones:
            clones[base] = fetch(base, mirror, build_user)
        return clones[base]

    try:
        if again and (problem := reviewable(requested, entries, chain)):
            print(problem, file=sys.stderr)
            return 2
        step("Refreshing a copy of the sync databases")
        satisfier = resolve.system_satisfier(syncdb.refresh())
        stuck: dict[str, str] = {}
        if rebuilds:
            step("Checking what's due for a rebuild")
            stuck = rebuild.stuck(rebuild.unmet(entries, satisfier), chain)
        due = (
            rebuild.due(
                entries,
                system.root,
                satisfier,
                ignore=checkout.config().rebuild_ignore,
                files_database=system.root / f"{system.name}.files",
                files={path.name for path in system.root.iterdir()},
                without=stuck,
            )
            if rebuilds
            else None
        )
        result = plan(
            entries,
            state,
            chain,
            satisfier,
            requested,
            clone_of,
            rebuilds=due,
            progress=step,
            again=again,
        )
    except network.Unreachable:
        raise
    except aurweb.AurError as error:
        print(error, file=sys.stderr)
        return 1
    for name, dependency in sorted(stuck.items()):
        if entries[name].base not in result.order:
            print(
                f"warning: {name}: held at {dependency} by its PKGBUILD, which nothing has any more",
                file=sys.stderr,
            )
    for name in result.gone:
        print(f"warning: {name}: in no registry any more (aur-status, repo autoremove)", file=sys.stderr)
    if requested and (warning := unnamed_rebuilds(due or {}, result.reasons)):
        print(warning, file=sys.stderr)
    # Ours that are there to replace a package but wouldn't, or are in the wrong folder for it
    step("Comparing local/ and overrides/ with what they replace")
    try:
        problems = build.misplaced(checkout)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        problems = [f"couldn't compare local/ and overrides/ with what they replace: {error}"]
    if problem := overrides.order_problem(system.name, overrides.repositories()):
        problems.append(problem)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    if vcs_record:
        recorded = {moved.base: {moved.source.key: moved.remote} for moved in result.moved.values()}
        commit.commit(commit.Change(system.name, vcs=recorded), system)
        print(f"Recorded the remotes' revisions of {len(result.moved)} VCS packages", file=sys.stderr)
        return 0
    if result.missing:
        for dependency, needers in sorted(result.missing.items()):
            print(f"Nothing satisfies {dependency} (needed by {', '.join(needers)})", file=sys.stderr)
        return 1
    if not result.order:
        print(f"{system.name} is up to date", file=sys.stderr)
        if (
            requested
            and not (prepare or installs)
            and (left := reinstall.to_install(requested, system.name, entries))
        ):
            print(left, file=sys.stderr)
        if prepare:
            failures.save(system.name, {})
            write_summary(system.name, result, [], 0)
        return 0
    if settings.dry_run:
        for base in result.order:
            print(f"{result.representative(base).registry}/{base}: {result.reasons[base]}")
        return 0
    # Review the AUR's packages, all of them before anything is built
    aur_bases = [base for base in result.order if result.representative(base).folder is None]
    approved: dict[str, review.Approval] = {}
    unasked: dict[str, review.Approval] = {}
    items: list[review.Pending] = []

    def record(decided: dict[str, review.Approval]) -> None:
        approvals.record(system, result.packages, state.reviewed, decided)

    for base in aur_bases:
        candidate = result.representative(base)
        item = approvals.pending(
            candidate,
            clone_of(base),
            state.reviewed.get(base),
            result.reasons[base],
            again and not {c.name for c in result.packages.values() if c.base == base}.isdisjoint(requested),
        )
        if item is None:
            approved[base] = approved_before(state.reviewed[base])
            before = state.reviewed[base].get("maintainers")
            if before is not None and (change := review.maintainers_changed(before, maintainers(candidate))):
                print(
                    f"warning: {base}: {change}; built from the commit approved before that", file=sys.stderr
                )
        elif no_review and item.warnings:
            print(f"warning: {base}: left out, {'; '.join(item.warnings)}", file=sys.stderr)
        elif no_review:
            if item.patch:
                print(f"warning: {base}: built without your edit of the last version", file=sys.stderr)
            approved[base] = unasked[base] = review.Approval(item.head)
        else:
            items.append(item)
    if items and not review.interactive():
        print(
            f"Not reviewed, left out (sync on a terminal reviews them): {' '.join(i.base for i in items)}",
            file=sys.stderr,
        )
    elif items:
        # Recorded however the review ends, so the next run asks only about the rest
        decided, quit = review.review(
            items, regenerate=lambda copy: copy.regenerate(build_user), record=record
        )
        if quit:
            print(
                f"Quit before building anything; {len(decided)} approvals are recorded",
                file=sys.stderr,
            )
            return 1
        approved.update(decided)
    if unasked:
        record(unasked)
    # state is still what it was before this review
    if same := unchanged(result, approved, state.reviewed):
        print(f"Nothing to build, reviewed without another edit: {' '.join(sorted(same))}", file=sys.stderr)
        result.order = [base for base in result.order if base not in same]
    waiting = [base for base in aur_bases if base not in approved and base not in same]
    # What the preparation failed at and has nothing new since: not again every time
    keys: dict[str, str] = {}
    failing: dict[str, failures.Failure] = {}
    if prepare:
        known = {base: f for base, f in failures.load(system.name).items() if base in result.order}
        keys = {
            base: build_key(result.representative(base), approved.get(base), result.reasons[base])
            for base in result.order
            if base not in waiting
        }
        failing = failures.waiting(known, keys, failures.now())
        failures.save(system.name, known)
        for base, failure in failing.items():
            print(
                f"{base}: failed {plural(failure.times, 'time')} as it is, tried again after "
                f"{failure.again:%Y-%m-%d %H:%M} UTC (pkgkiln sync does now)",
                file=sys.stderr,
            )
    left_out = without(result, {*waiting, *failing})
    queue = [base for base in result.order if base not in left_out]
    for base in result.order:
        mark = "left out" if base in left_out else result.reasons[base]
        print(f"{result.representative(base).registry}/{base}: {mark}", file=sys.stderr)
    if not queue:
        if prepare:
            write_summary(system.name, result, waiting, 0)
        return 0
    folders = []
    for base in queue:
        candidate = result.representative(base)
        if candidate.folder is not None:
            folders.append(str(candidate.folder.relative_to(worktree.root)))
        else:
            workcopy.checkout(clone_of(base), approved[base].commit, approved[base].patch, build_user)
            folders.append(str(clone_of(base)))
    if build_user and (outdated := outdated_builds(system.name, entries, satisfier, chain)):
        print(f"Prepared for what Arch Linux had before, built again: {' '.join(outdated)}", file=sys.stderr)
        drop_staged(system.name, set(outdated))
    settings.add = not prepare
    settings.stage = prepare
    if settings.system_repo is None:
        settings.system_repo = True
    try:
        status = build.run_build(worktree, [], settings, planned=folders)
    except KeyboardInterrupt:
        if upgraded:
            remove_worktree(checkout, worktree.root)
        raise
    if prepare:
        if status and not network.online(checkout.config().remote):
            print("The network went away during the build", file=sys.stderr)
            status = network.TRY_AGAIN
        if status != network.TRY_AGAIN:
            outcome = build.Outcome.load(system_side.staging(system.name)) if status else None
            if outcome or not status:
                # By their folders, which the outcome names them by
                bases = {Path(folder).name: base for folder, base in zip(folders, queue, strict=True)}
                failed = {bases[name] for name in (outcome.failed if outcome else []) if name in bases}
                skipped = {bases[name] for name in (outcome.skipped if outcome else {}) if name in bases}
                tried = {base: keys[base] for base in queue if base not in skipped}
                now = failures.after(failures.load(system.name), tried, failed, failures.now())
                failures.save(system.name, now)
        # Published by a person, with the records (sync on a terminal)
        write_summary(system.name, result, waiting, status)
        return status
    # What the build added, also when another package failed: the VCS revisions it was built from,
    # and the packages asked for that are there now
    after = read_database(system.db)
    built = added_bases(entries, after) & set(queue)
    if upgraded:
        added = [f for f in upgraded if status == 0 or Srcinfo.load(worktree.root / f).pkgbase in built]
        for patch in write_patches(worktree, added, system.name):
            print(
                f"Upgraded, built from {patch}: git apply it in your checkout, then commit",
                file=sys.stderr,
            )
        remove_worktree(checkout, worktree.root)
    recorded = {
        base: {result.moved[base].source.key: result.moved[base].remote}
        for base in built
        if base in result.moved
    }
    # Named to review them, not to keep them
    marked = [] if again else [name for name in requested if name in after]
    # The edits the repository has now
    done = {
        base: {key: value for key, value in entry.items() if key != "unbuilt"}
        for base, entry in RepoState.load(system.name).reviewed.items()
        if base in built and entry.get("unbuilt")
    }
    if recorded or marked or done:
        commit.commit(commit.Change(system.name, reviewed=done, vcs=recorded, explicit=marked), system)
    return status
