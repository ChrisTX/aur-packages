"""Running git, and the remotes of the AUR and of Arch Linux's packaging."""

import os
import subprocess


def git(*arguments: str, env: dict[str, str] | None = None, stdin: str | None = None) -> str:
    """The output of a git command, which has to succeed."""
    environment = {**os.environ, **env} if env else None
    return subprocess.run(
        ["git", *arguments], input=stdin, capture_output=True, text=True, check=True, env=environment
    ).stdout.strip()


def write_commit(source: str, tree: str, parent: str | None) -> str | None:
    """A copy of a commit with another tree and parent, as git subtree split makes them: its author,
    committer and message, without its signature. None for one in another encoding than UTF-8."""
    commit = subprocess.run(["git", "cat-file", "commit", source], capture_output=True, check=True).stdout
    headers, _, message = commit.partition(b"\n\n")
    kept = [line for line in headers.split(b"\n") if line.startswith((b"author ", b"committer "))]
    if b"\nencoding " in headers:
        return None
    parents = [f"parent {parent}".encode()] if parent else []
    copy = b"\n".join([f"tree {tree}".encode(), *parents, *kept, b"", message])
    command = ["git", "hash-object", "-t", "commit", "-w", "--stdin"]
    return subprocess.run(command, input=copy, capture_output=True, check=True).stdout.decode().strip()


def paths(command: str, *arguments: str) -> list[str]:
    """The paths a git command lists, NUL-separated (-z right after the command, never after a --):
    as they are, without the quoting of unusual characters (core.quotePath) of the line-separated
    output, and unstripped.
    """
    output = subprocess.run(
        ["git", command, "-z", *arguments], capture_output=True, text=True, check=True
    ).stdout
    return [path for path in output.split("\0") if path]


def clean_ignored(folder: str) -> list[str]:
    """Delete the files of a folder its .gitignore ignores, like a package's downloads, git
    checkouts and build logs, before git rm takes the .gitignore away, which would leave them for
    REUSE to complain about; git checkouts included (-ff). Untracked files that aren't ignored may
    be work of one's own: if there are any, nothing is deleted, and they are returned.
    """
    untracked = paths("ls-files", "--others", "--exclude-standard", "--", folder)
    if not untracked:
        git("clean", "-ffdXq", "--", folder)
    return untracked


def ok(*arguments: str) -> bool:
    """Whether a git command succeeds, quietly."""
    return subprocess.run(["git", *arguments], capture_output=True, check=False).returncode == 0


def run(*arguments: str) -> int:
    """A git command whose output goes to the terminal, as its exit code."""
    return subprocess.run(["git", *arguments], check=False).returncode


def sign() -> list[str]:
    """-S for the commits made with commit-tree and subtree, if commits are signed (commit.gpgsign)."""
    signing = subprocess.run(
        ["git", "config", "--bool", "commit.gpgsign"], capture_output=True, text=True, check=False
    ).stdout.strip()
    return ["-S"] if signing == "true" else []


def aur_url(pkgbase: str) -> str:
    """The AUR's git repository of a package, read-only over HTTPS ($PKGKILN_AUR for the tests)."""
    return f"{os.environ.get('PKGKILN_AUR', 'https://aur.archlinux.org')}/{pkgbase}.git"


def aur_push_url(pkgbase: str) -> str:
    """The AUR's git repository of a package to push to, over SSH: at aurpublish's
    aurpublish.remoteUrl if set, as aurpublish took it, else aur@aur.archlinux.org ($PKGKILN_AUR
    for the tests, whose fake AUR takes pushes)."""
    if test := os.environ.get("PKGKILN_AUR"):
        return f"{test}/{pkgbase}.git"
    configured = subprocess.run(
        ["git", "config", "--get", "aurpublish.remoteUrl"], capture_output=True, text=True, check=False
    ).stdout.strip()
    if configured:
        return f"{configured.rstrip('/')}/{pkgbase}.git"
    return f"ssh://aur@aur.archlinux.org/{pkgbase}.git"


def aur_head(pkgbase: str) -> str | None:
    """The AUR's master of a package, empty if the AUR doesn't have it, None if it couldn't be reached."""
    result = subprocess.run(
        ["git", "ls-remote", aur_url(pkgbase), "refs/heads/master"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.split("\t", 1)[0].strip()
