"""The review of AUR packages before they're built: a decision per package, about what is new only
(docs/design/library.md, step 5).

For each package of a run whose fetched commit isn't the one reviewed: its files in a view (view.py),
the changed ones since the reviewed commit, or all in full when it was never reviewed, which can be
edited there, then a question (a approve, s skip, c commits, d diff, f files, e a shell, q quit);
commit by commit if wanted, approving up to one of them. An edit is approved after its .SRCINFO and
checksums are updated, and kept as a patch with the approval (workcopy.py). A change of maintainers on the AUR, or a history that doesn't descend from the reviewed
commit, is shown first and makes approval need the package's name typed, not a key. All packages are
reviewed before anything is built; without a terminal nothing is approved.
"""

import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pkgkiln import system, view
from pkgkiln.reveal import reveal
from pkgkiln.style import BOLD, WARNING, paint, question
from pkgkiln.workcopy import WorkCopy

Ask = Callable[[str], str]
Show = Callable[[str], None]
Browse = Callable[[WorkCopy, str, bool], None]
Regenerate = Callable[[WorkCopy], None]


@dataclass(frozen=True)
class Approval:
    """What was approved: a commit, and the person's edit of it as a patch."""

    commit: str
    patch: str = ""


Record = Callable[[dict[str, Approval]], None]


def maintainers_changed(before: Sequence[str], now: Sequence[str]) -> str:
    """How a package's maintainers on the AUR changed since its review, empty if they didn't: anyone
    can adopt an orphaned package, and push to it from then on."""
    if sorted(before) == sorted(now):
        return ""
    return f"maintainers changed: {', '.join(before) or 'none'} -> {', '.join(now) or 'none'}"


@dataclass
class Pending:
    """A package to review: its clone, the commit reviewed (None if never) and the one to review."""

    base: str
    clone: Path
    head: str
    reviewed: str | None = None
    maintainers: list[str] = field(default_factory=list)
    reviewed_maintainers: list[str] | None = None
    descends: bool = True
    # The edit the reviewed commit was approved with
    patch: str = ""
    # Reviewed at this commit already, and asked for once more
    again: bool = False
    # Who submitted it to the AUR, and when
    submitted: str = ""
    # The version on the AUR, and since when it's flagged out of date there: worth knowing, or an edit,
    # but no reason not to trust it, as the warnings are
    version: str = ""
    flagged: str = ""
    # Why the run builds it: a new version, or what needs it
    reason: str = ""

    @property
    def warnings(self) -> list[str]:
        """What needs the package's name typed to approve it."""
        found = []
        if self.reviewed is not None and not self.descends:
            found.append(
                f"its history doesn't descend from the reviewed commit {self.reviewed[:12]}: review all of it"
            )
        if self.reviewed_maintainers is not None and (
            change := maintainers_changed(self.reviewed_maintainers, self.maintainers)
        ):
            found.append(f"its {change}")
        return found


def git(clone: Path, *arguments: str) -> str:
    """git in a clone, also one of the build user's, which the review only reads. What isn't UTF-8 (a
    Latin-1 patch) is escaped, so that it's shown rather than left out."""
    output = subprocess.run(system.git(clone, *arguments), capture_output=True, check=True).stdout
    return output.decode("utf-8", "backslashreplace")


def fetched_head(clone: Path) -> str:
    """The commit fetched last: the remote's branch of the clone (origin/HEAD, else its branch)."""
    for ref in ("origin/HEAD", f"origin/{git(clone, 'rev-parse', '--abbrev-ref', 'HEAD').strip()}"):
        result = subprocess.run(
            system.git(clone, "rev-parse", "--verify", "--quiet", ref),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return git(clone, "rev-parse", "HEAD").strip()


def pending(
    base: str,
    clone: Path,
    reviewed: dict[str, Any] | None,
    maintainers: Sequence[str],
    again: bool = False,
) -> Pending | None:
    """What there is to review of a package, None if its fetched commit is the reviewed one, unless
    it's to be reviewed again."""
    head = fetched_head(clone)
    commit = reviewed.get("commit") if reviewed else None
    if commit == head and not again:
        return None
    descends = True
    if commit:
        result = subprocess.run(
            system.git(clone, "merge-base", "--is-ancestor", commit, head),
            capture_output=True,
            check=False,
        )
        descends = result.returncode == 0
    return Pending(
        base,
        clone,
        head,
        commit,
        list(maintainers),
        list(reviewed["maintainers"]) if reviewed and "maintainers" in reviewed else None,
        descends,
        reviewed.get("patch", "") if reviewed else "",
        commit == head,
    )


def commits(item: Pending) -> list[str]:
    """The commits to review, oldest first: since the reviewed one, or all of them."""
    span = f"{item.reviewed}..{item.head}" if item.reviewed and item.descends else item.head
    return git(item.clone, "rev-list", "--reverse", span).split()


def shell(copy: WorkCopy) -> None:
    """A shell in the files of the commit to review; what it changes is an edit, as in the view."""
    print(f"A shell in {copy.files}; what you change there is your edit, exit returns", file=sys.stderr)
    subprocess.run([os.environ.get("SHELL") or "/bin/sh"], cwd=copy.files, check=False)


def warn(message: str) -> None:
    print(f"  {paint('warning:', WARNING, sys.stderr)} {message}", file=sys.stderr)


def confirm(item: Pending, ask: Ask) -> bool:
    """Approval: a key, or with warnings the package's name typed."""
    if not item.warnings:
        return True
    return ask(f"Type {paint(item.base, BOLD)} to approve it despite the above: ").strip() == item.base


def by_commit(item: Pending, ask: Ask, show: Show) -> str | None:
    """Go through the commits oldest first; the commit approved up to, None if none."""
    listed = commits(item)
    for index, commit in enumerate(listed, 1):
        show(reveal(git(item.clone, "show", "--stat", "--patch", "--no-color", "--format=fuller", commit)))
        answer = ask(
            question(
                f"{item.base}: commit {index}/{len(listed)} {commit[:12]}",
                {"n": "next", "a": "approve up to here", "s": "stop"},
            )
        )
        if answer.startswith("a"):
            return commit if confirm(item, ask) else None
        if answer.startswith("s"):
            return None
    return None


def approve_edited(item: Pending, copy: WorkCopy, ask: Ask, show: Show, regenerate: Regenerate) -> str | None:
    """Approve a package with the person's edit: update what the edit makes stale, show all that
    differs from the AUR's commit then, and ask again; the edit as a patch, None if not approved."""
    print(f":: Updating {item.base}'s .SRCINFO, and its checksums if the sources changed…", file=sys.stderr)
    try:
        regenerate(copy)
    except (OSError, RuntimeError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f"Couldn't update them, so {item.base} isn't approved: {error}", file=sys.stderr)
        return None
    show(copy.diff(copy.head))
    answer = ask(
        question(f"{item.base}: approve it with this edit", {"y": "yes", "n": "back to the question"})
    )
    return copy.patch() if answer.strip() == "y" else None


def review(
    items: Sequence[Pending],
    ask: Ask = input,
    show: Show = view.show_diff,
    browse: Browse = view.browse,
    open_shell: Callable[[WorkCopy], None] = shell,
    regenerate: Regenerate = lambda copy: copy.regenerate(build_user=False),
    record: Record = lambda approved: None,
) -> tuple[dict[str, Approval], bool]:
    """Review packages, one after the other: what was approved for each, by pkgbase (those skipped
    are left out), and whether the run was quit. record gets what was approved however the review
    ends, also by q, Ctrl-C, an error or a terminal that's gone (SIGHUP, a lost SSH connection)."""
    approved: dict[str, Approval] = {}
    before = signal.signal(signal.SIGHUP, lambda number, frame: sys.exit(128 + number))
    try:
        for index, item in enumerate(items, 1):
            since = item.reviewed if item.descends and not item.again else None
            if item.again:
                state = "in full, reviewed before"
            else:
                state = f"since {since[:12]}" if since else "in full, never reviewed"
            name = f"{item.base} {item.version}".rstrip()
            title = f"[{index}/{len(items)}] {name}: {item.head[:12]}, {state}"
            print(f"\n{paint(title, BOLD, sys.stderr)}", file=sys.stderr)
            people = f"by {', '.join(item.maintainers)}" if item.maintainers else "orphaned"
            print(f"  {people}{f', {item.submitted}' if item.submitted else ''}", file=sys.stderr)
            if item.reason:
                print(f"  {item.reason}", file=sys.stderr)
            if item.flagged:
                print(f"  {paint(item.flagged, WARNING, sys.stderr)}", file=sys.stderr)
                title = f"{item.flagged} · {title}"
            # In the view as well, which covers what is printed before it
            title += f", {people}"
            if item.warnings:
                title = f"WARNING, {'; '.join(item.warnings)} · {title}"
            if item.reason:
                title += f"\n{item.reason}"
            with tempfile.TemporaryDirectory(prefix=f"pkgkiln-review-{item.base}-") as folder:
                copy = WorkCopy(Path(folder), item.clone, item.head, since)
                approval, quit = decide(item, copy, title, ask, show, browse, open_shell, regenerate)
            if quit:
                return approved, True
            if approval:
                approved[item.base] = approval
        return approved, False
    finally:
        signal.signal(signal.SIGHUP, before)
        if approved:
            record(approved)


def decide(
    item: Pending,
    copy: WorkCopy,
    title: str,
    ask: Ask,
    show: Show,
    browse: Browse,
    open_shell: Callable[[WorkCopy], None],
    regenerate: Regenerate,
) -> tuple[Approval | None, bool]:
    """The question for one package: what was approved, None if skipped, and whether to quit."""
    for warning in item.warnings:
        warn(warning)
    if item.patch:
        if copy.apply(item.patch):
            print("  Your edit of the reviewed commit is applied again; r drops it", file=sys.stderr)
        else:
            warn("your edit of the reviewed commit doesn't apply to this one, so it's left out")
    browse(copy, title, False)
    while True:
        edited = copy.edited
        answer = ask(
            question(
                item.base,
                {
                    "a": "approve",
                    "s": "skip",
                    "c": "commits",
                    "d": "diff",
                    "f": "files",
                    "e": "shell",
                    **({"r": "drop the edit"} if edited else {}),
                    "q": "quit",
                },
                ", ".join(filter(None, (item.flagged, "edited" if edited else ""))),
            )
        ).strip()
        if answer == "a":
            if not confirm(item, ask):
                continue
            if not edited:
                return Approval(item.head), False
            if patch := approve_edited(item, copy, ask, show, regenerate):
                return Approval(item.head, patch), False
        elif answer == "s":
            return None, False
        elif answer == "c":
            if edited:
                print("The commits are the AUR's, without your edit", file=sys.stderr)
            if commit := by_commit(item, ask, show):
                return Approval(commit), False
        elif answer == "d":
            browse(copy, title, False)
        elif answer == "f":
            browse(copy, title, True)
        elif answer == "e":
            open_shell(copy)
        elif answer == "r":
            copy.reset()
        elif answer == "q":
            return None, True


def interactive() -> bool:
    """Whether there is someone to ask: a terminal on stdin and stderr."""
    return sys.stdin.isatty() and sys.stderr.isatty() and shutil.which("git") is not None
