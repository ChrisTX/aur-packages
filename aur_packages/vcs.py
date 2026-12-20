"""The VCS sources of packages, and whether their remotes have moved on (docs/design/library.md,
step 5).

aurutils can't tell whether a -git package has new commits without running makepkg; here the
revision each build used is recorded, by source, in the repository's state, and compared with the
remote's, cheaply: git ls-remote, hg identify, svn info, in parallel. A source pinned to a tag or
commit never changes. Without a recorded revision (a package built before pkgkiln), the commit in a
pkgver like git describe's (….r84.g5b0aa72) stands in for a git source's.
"""

import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from aur_packages.srcinfo import Srcinfo

KINDS = ("git", "hg", "svn", "bzr", "fossil")
# The pkgbases that build from a VCS's latest revision, as aur vercmp-devel takes them; other packages
# list unpinned git sources too, for submodules, whose revision the parent repository's commit decides
SUFFIXES = tuple(f"-{kind}" for kind in (*KINDS, "darcs", "cvs"))
SOURCE = re.compile(r"^(?:(?P<name>[^:/]+)::)?(?P<kind>git|hg|svn|bzr|fossil)\+(?P<url>[^#?]+)(?P<rest>.*)$")


@dataclass(frozen=True)
class VcsSource:
    """A VCS source: its kind, URL and what it follows (branch=…, or nothing for the default)."""

    kind: str
    url: str
    fragment: str = ""

    @property
    def pinned(self) -> bool:
        """Whether it names a tag, commit or revision, which never changes."""
        return self.fragment.split("=", 1)[0] in ("tag", "commit", "revision")

    @property
    def key(self) -> str:
        """How the state records it: the URL, with what it follows."""
        return f"{self.url}#{self.fragment}" if self.fragment else self.url


def sources(srcinfo: Srcinfo, carch: str = "x86_64") -> list[VcsSource]:
    """The VCS sources of a package, those of its architecture included."""
    found = []
    for entry in (*srcinfo.base.get("source", []), *srcinfo.base.get(f"source_{carch}", [])):
        if match := SOURCE.match(entry):
            fragment = match["rest"].split("?", 1)[0].removeprefix("#")
            found.append(VcsSource(match["kind"], match["url"], fragment))
    return found


def remote_revision(source: VcsSource) -> str | None:
    """The revision the remote has of what a source follows; None for a pinned one, a kind without a
    cheap way to ask (bzr, fossil), or a remote that doesn't answer."""
    if source.pinned:
        return None
    name, _, value = source.fragment.partition("=")
    try:
        if source.kind == "git":
            ref = f"refs/heads/{value}" if name == "branch" else "HEAD"
            out = subprocess.run(
                ["git", "ls-remote", "--", source.url, ref],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout
            return out.split()[0] if out.split() else None
        if source.kind == "hg":
            out = subprocess.run(
                ["hg", "identify", "--id", "-r", value if name == "branch" else "default", source.url],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout
            return out.strip() or None
        if source.kind == "svn":
            out = subprocess.run(
                ["svn", "info", "--show-item", "revision", source.url],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout
            return out.strip() or None
    except subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError:
        return None
    return None


def described_commit(pkgver: str) -> str:
    """The abbreviated commit of a pkgver like git describe's (….r84.g5b0aa72), empty without one."""
    match = re.search(r"\.g([0-9a-f]{7,40})$", pkgver)
    return match[1] if match else ""


@dataclass(frozen=True)
class Moved:
    """A source whose remote has moved on from the revision a package was built from."""

    base: str
    source: VcsSource
    built: str
    remote: str


def moved(
    packages: Mapping[str, Srcinfo],
    recorded: Mapping[str, Mapping[str, str]],
    remote: Callable[[VcsSource], str | None] = remote_revision,
) -> list[Moved]:
    """The VCS packages (a pkgbase with a VCS suffix, SUFFIXES) whose main source, the first
    unpinned VCS one, which pkgver() describes, has moved on from the recorded revision (else the
    commit of a git-describe pkgver). Without either it counts as moved, so a package built before
    pkgkiln is built once; sync --vcs-record avoids that."""
    checks: list[tuple[str, VcsSource, str]] = []
    for base, srcinfo in packages.items():
        if not base.endswith(SUFFIXES):
            continue
        main = next((source for source in sources(srcinfo) if not source.pinned), None)
        if main is None:
            continue
        described = described_commit(srcinfo.first("pkgver")) if main.kind == "git" else ""
        checks.append((base, main, recorded.get(base, {}).get(main.key) or described))
    with ThreadPoolExecutor(max_workers=8) as pool:
        revisions = list(pool.map(lambda check: remote(check[1]), checks))
    found = []
    for (base, source, built), revision in zip(checks, revisions, strict=True):
        if revision is None:
            continue
        if not built or not revision.startswith(built):
            found.append(Moved(base, source, built, revision))
    return found


def record(
    recorded: dict[str, dict[str, str]], base: str, revisions: Sequence[tuple[VcsSource, str]]
) -> None:
    """Record the revisions a build of a pkgbase used, by source."""
    recorded[base] = {source.key: revision for source, revision in revisions}
