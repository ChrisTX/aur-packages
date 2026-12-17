"""The archives of GitHub repositories a package downloads, rebuilt from git when GitHub refuses them.

GitHub's archive downloads (github.com/OWNER/REPO/archive/REF.tar.gz) redirect to codeload, which
generates them and throttles that by IP address, without regard to a token: it can refuse the archive
of a large repository with HTTP 429 for hours, while others still download. GitHub generates them
with git archive and gzip -n, so a shallow fetch of the ref, over git's own protocol rather than
codeload, rebuilds them byte for byte; the package's checksums decide whether it did.
"""

import functools
import hashlib
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aur_packages.srcinfo import Srcinfo

ARCHIVE = re.compile(r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/archive/(?P<ref>.+)\.tar\.gz")
# The checksum arrays of makepkg, by the hashlib function of each
ALGORITHMS: dict[str, Callable[[bytes], Any]] = {
    "md5sums": hashlib.md5,
    "sha1sums": hashlib.sha1,
    "sha224sums": hashlib.sha224,
    "sha256sums": hashlib.sha256,
    "sha384sums": hashlib.sha384,
    "sha512sums": hashlib.sha512,
    "b2sums": hashlib.blake2b,
}


class SourceError(Exception):
    """An archive that could neither be downloaded nor rebuilt."""


@dataclass(frozen=True)
class Archive:
    """A GitHub archive among a package's sources: its file name, URL and checksums."""

    name: str
    url: str
    owner: str
    repo: str
    ref: str
    checksums: dict[str, str]

    def prefixes(self) -> list[str]:
        """The folders GitHub's archive may have its files in: REPO-REF, where a ref of refs/tags/
        or refs/heads/ counts without it, and a tag like v1.2 may count without its v as well."""
        ref = re.sub(r"^refs/(tags|heads)/", "", self.ref)
        names = [f"{self.repo}-{ref}"]
        if re.match(r"v\d", ref):
            names.append(f"{self.repo}-{ref[1:]}")
        return names


def archives(srcinfo: Srcinfo) -> list[Archive]:
    """The GitHub archives among the sources, of every architecture, with a checksum to verify them by."""
    found = []
    for key, sources in srcinfo.base.items():
        if key != "source" and not key.startswith("source_"):
            continue
        suffix = key.removeprefix("source")
        for index, source in enumerate(sources):
            name, separator, url = source.partition("::")
            if not separator:
                name, url = source.rsplit("/", 1)[-1], source
            match = ARCHIVE.fullmatch(url)
            if not match:
                continue
            checksums = {
                array: sums[index]
                for array in ALGORITHMS
                if (sums := srcinfo.base.get(array + suffix)) and index < len(sums) and sums[index] != "SKIP"
            }
            if checksums:
                found.append(Archive(name, url, match["owner"], match["repo"], match["ref"], checksums))
    return found


def matches(path: Path, checksums: dict[str, str]) -> bool:
    """Whether a file has all of the checksums."""
    data = path.read_bytes()
    return all(ALGORITHMS[array](data).hexdigest() == value for array, value in checksums.items())


@functools.cache
def configured_srcdest() -> Path | None:
    """SRCDEST of makepkg's configuration as makepkg loads it (the user's included), if a folder."""
    script = 'set +u; source /usr/share/makepkg/util.sh; load_makepkg_config; printf %s "$SRCDEST"'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    path = Path(result.stdout) if result.stdout else None
    return path if path and path.is_dir() else None


def srcdest(package: Path) -> Path:
    """Where makepkg looks for the package's downloads: SRCDEST, if it's a folder, as makechrootpkg
    takes it, else the package's folder."""
    return configured_srcdest() or package


def download(archive: Archive, target: Path) -> str:
    """Download an archive, as makepkg does but trying once: a retry only adds to a throttling.
    Returns curl's error, empty if the download worked."""
    result = subprocess.run(
        ["curl", "-qgb", "", "-fLsS", "-o", str(target), archive.url],
        capture_output=True,
        text=True,
        check=False,
    )
    return "" if result.returncode == 0 else result.stderr.strip() or f"curl exited with {result.returncode}"


def git_url(archive: Archive) -> str:
    return f"https://github.com/{archive.owner}/{archive.repo}.git"


def rebuild(archive: Archive, target: Path, url: str) -> bool:
    """Rebuild an archive from a shallow fetch of its ref into target, if one of its prefixes gives
    its checksums."""
    with tempfile.TemporaryDirectory(prefix=".aur-packages-git-", dir=target.parent) as work:

        def git(*arguments: str) -> None:
            subprocess.run(["git", "-C", work, *arguments], check=True, stdout=subprocess.DEVNULL)

        git("init", "--quiet")
        git("fetch", "--quiet", "--depth", "1", url, archive.ref)
        for prefix in archive.prefixes():
            with target.open("wb") as output:
                tar = subprocess.Popen(
                    [
                        "git",
                        "-C",
                        work,
                        "archive",
                        "--format=tar",
                        f"--prefix={prefix}/",
                        "FETCH_HEAD^{commit}",
                    ],
                    stdout=subprocess.PIPE,
                )
                gzip = subprocess.run(["gzip", "-cn"], stdin=tar.stdout, stdout=output, check=False)
                if tar.stdout:
                    tar.stdout.close()
                if tar.wait() or gzip.returncode:
                    raise subprocess.CalledProcessError(
                        tar.returncode or gzip.returncode, "git archive | gzip -cn"
                    )
            if matches(target, archive.checksums):
                return True
    return False


def fetch(
    package: Path,
    downloader: Callable[[Archive, Path], str] = download,
    url: Callable[[Archive], str] = git_url,
) -> list[str]:
    """Download the package's GitHub archives that makepkg doesn't have yet, rebuilding those GitHub
    refuses from git. Returns the names of the archives rebuilt; raises SourceError for one neither
    gives with its checksums."""
    destination = srcdest(package)
    rebuilt = []
    for archive in archives(Srcinfo.load(package)):
        target = destination / archive.name
        if target.exists():
            continue
        partial = target.with_name(f".{target.name}.part")
        try:
            error = downloader(archive, partial)
            if not error:
                partial.rename(target)
                continue
            print(
                f">>> {package.name}: GitHub refused {archive.name} ({error}), rebuilding it from git",
                file=sys.stderr,
            )
            try:
                found = rebuild(archive, partial, url(archive))
            except subprocess.CalledProcessError as failure:
                raise SourceError(f"{archive.name}: {error}, and git failed as well: {failure}") from None
            if not found:
                raise SourceError(
                    f"{archive.name}: {error}, and rebuilt from git, it doesn't have the checksums of the PKGBUILD"
                )
            partial.rename(target)
            rebuilt.append(archive.name)
            print(f">>> {package.name}: rebuilt {archive.name}, its checksums match", file=sys.stderr)
        finally:
            partial.unlink(missing_ok=True)
    return rebuilt
