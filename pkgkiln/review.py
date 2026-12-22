"""The review of AUR packages before they're built: a decision per package, about what is new only
(docs/design/library.md, step 5).

For each package of a run whose fetched commit isn't the one reviewed: a question, not a pager (a
approve, s skip, c commits, d diff, f files, e a shell, q quit); its changes since the reviewed commit
only, or its files in full when it was never reviewed; commit by commit if wanted, approving up to
one of them. A change of maintainers on the AUR, or a history that doesn't descend from the reviewed
commit, is shown first and makes approval need the package's name typed, not a key. All packages are
reviewed before anything is built; without a terminal nothing is approved.
"""

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pkgkiln import system

Ask = Callable[[str], str]
Show = Callable[[str], None]
Record = Callable[[dict[str, str]], None]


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

    @property
    def warnings(self) -> list[str]:
        """What needs the package's name typed to approve it."""
        found = []
        if self.reviewed is not None and not self.descends:
            found.append(
                f"its history doesn't descend from the reviewed commit {self.reviewed[:12]}: review all of it"
            )
        if self.reviewed_maintainers is not None and sorted(self.maintainers) != sorted(
            self.reviewed_maintainers
        ):
            found.append(
                f"its maintainers changed: {', '.join(self.reviewed_maintainers) or 'none'} -> "
                f"{', '.join(self.maintainers) or 'none'}"
            )
        return found


def git(clone: Path, *arguments: str) -> str:
    """git in a clone, also one of the build user's, which the review only reads. What isn't UTF-8 (a
    Latin-1 patch) is escaped, so that it's shown rather than left out."""
    return git_bytes(clone, *arguments).decode("utf-8", "backslashreplace")


def git_bytes(clone: Path, *arguments: str) -> bytes:
    """git's output as it is, for files that needn't be text."""
    return subprocess.run(system.git(clone, *arguments), capture_output=True, check=True).stdout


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
    base: str, clone: Path, reviewed: dict[str, Any] | None, maintainers: Sequence[str]
) -> Pending | None:
    """What there is to review of a package, None if its fetched commit is the reviewed one."""
    head = fetched_head(clone)
    commit = reviewed.get("commit") if reviewed else None
    if commit == head:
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
    )


def changes(item: Pending) -> str:
    """The combined diff since the reviewed commit, or the files in full when there is none to diff
    against (never reviewed, or a history that doesn't descend from it)."""
    if item.reviewed and item.descends:
        return git(item.clone, "diff", "--stat", "--patch", item.reviewed, item.head)
    return files(item)


def files(item: Pending) -> str:
    """The files of the commit to review, in full."""
    names = git_bytes(item.clone, "ls-tree", "-r", "-z", "--name-only", item.head).split(b"\0")
    return "".join(
        f"==> {name.decode('utf-8', 'backslashreplace')} <==\n"
        f"{readable(git_bytes(item.clone, 'show', f'{item.head}:{os.fsdecode(name)}'))}\n"
        for name in names
        if name
    )


def readable(content: bytes) -> str:
    """A file's content to read: a binary one (with a NUL byte, as git tells them) is only named as
    such, never left out silently; other bytes that aren't UTF-8 are escaped."""
    if b"\0" in content:
        checksum = hashlib.sha256(content).hexdigest()
        return (
            f"(binary, not shown: {len(content)} bytes, sha256 {checksum}; e opens a shell to look at it)\n"
        )
    return content.decode("utf-8", "backslashreplace")


def commits(item: Pending) -> list[str]:
    """The commits to review, oldest first: since the reviewed one, or all of them."""
    span = f"{item.reviewed}..{item.head}" if item.reviewed and item.descends else item.head
    return git(item.clone, "rev-list", "--reverse", span).split()


def pager(text: str) -> None:
    """Show text in $PAGER (less) on a terminal, else print it."""
    if not sys.stdout.isatty():
        print(text)
        return
    command = os.environ.get("PAGER") or "less -R"
    subprocess.run(command, shell=True, input=text, text=True, check=False)


def shell(item: Pending) -> None:
    """A shell in the files of the commit to review, a copy removed afterwards: extracted, as the
    clone may be the build user's, which the review only reads."""
    with tempfile.TemporaryDirectory(prefix=f"pkgkiln-review-{item.base}-") as folder:
        archive = subprocess.run(
            system.git(item.clone, "archive", item.head), capture_output=True, check=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", folder], input=archive, check=True)
        print(f"A shell in {item.base} at {item.head[:12]}; exit to return to the review", file=sys.stderr)
        subprocess.run([os.environ.get("SHELL") or "/bin/sh"], cwd=folder, check=False)


def confirm(item: Pending, ask: Ask) -> bool:
    """Approval: a key, or with warnings the package's name typed."""
    if not item.warnings:
        return True
    return ask(f"Type {item.base} to approve it despite the above: ").strip() == item.base


def by_commit(item: Pending, ask: Ask, show: Show) -> str | None:
    """Go through the commits oldest first; the commit approved up to, None if none."""
    listed = commits(item)
    for index, commit in enumerate(listed, 1):
        show(git(item.clone, "show", "--stat", "--patch", "--format=fuller", commit))
        answer = ask(
            f"{item.base}: commit {index}/{len(listed)} {commit[:12]}: n next, a approve up to here, s stop? "
        )
        if answer.startswith("a"):
            return commit if confirm(item, ask) else None
        if answer.startswith("s"):
            return None
    return None


def review(
    items: Sequence[Pending],
    ask: Ask = input,
    show: Show = pager,
    open_shell: Callable[[Pending], None] = shell,
    record: Record = lambda approved: None,
) -> tuple[dict[str, str], bool]:
    """Review packages, one after the other: the commit approved for each, by pkgbase (those skipped
    are left out), and whether the run was quit. record gets what was approved however the review
    ends, also by q, Ctrl-C, an error or a terminal that's gone (SIGHUP, a lost SSH connection)."""
    approved: dict[str, str] = {}
    before = signal.signal(signal.SIGHUP, lambda number, frame: sys.exit(128 + number))
    try:
        return approved, ask_each(items, approved, ask, show, open_shell)
    finally:
        signal.signal(signal.SIGHUP, before)
        if approved:
            record(approved)


def ask_each(
    items: Sequence[Pending],
    approved: dict[str, str],
    ask: Ask,
    show: Show,
    open_shell: Callable[[Pending], None],
) -> bool:
    """The question for each package, adding what's approved to approved; whether the run was quit."""
    for index, item in enumerate(items, 1):
        state = (
            f"since {item.reviewed[:12]}" if item.reviewed and item.descends else "in full, never reviewed"
        )
        print(f"\n[{index}/{len(items)}] {item.base}: {item.head[:12]}, {state}", file=sys.stderr)
        for warning in item.warnings:
            print(f"  warning: {warning}", file=sys.stderr)
        show(changes(item))
        while True:
            answer = ask(
                f"{item.base}: a approve, s skip, c commits, d diff, f files, e shell, q quit? "
            ).strip()
            if answer == "a":
                if confirm(item, ask):
                    approved[item.base] = item.head
                    break
            elif answer == "s":
                break
            elif answer == "c":
                if commit := by_commit(item, ask, show):
                    approved[item.base] = commit
                    break
            elif answer == "d":
                show(changes(item))
            elif answer == "f":
                show(files(item))
            elif answer == "e":
                open_shell(item)
            elif answer == "q":
                return True
    return False


def interactive() -> bool:
    """Whether there is someone to ask: a terminal on stdin and stderr."""
    return sys.stdin.isatty() and sys.stderr.isatty() and shutil.which("git") is not None
