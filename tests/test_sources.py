"""GitHub archives, rebuilt from git when GitHub refuses them."""

import hashlib
import subprocess
from pathlib import Path

import pytest

from aur_packages import sources
from aur_packages.srcinfo import Srcinfo


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *arguments], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    """A repository standing in for GitHub's, with a commit and a tag v1.2."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    git(repo, "init", "--quiet")
    (repo / "README").write_text("hello\n")
    git(repo, "add", "README")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--quiet", "-m", "first")
    git(repo, "tag", "v1.2")
    return repo


def archive_of(repo: Path, prefix: str) -> bytes:
    tar = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", f"--prefix={prefix}/", "HEAD"],
        check=True,
        capture_output=True,
    ).stdout
    return subprocess.run(["gzip", "-cn"], input=tar, check=True, capture_output=True).stdout


def package(tmp_path: Path, ref: str, name: str, data: bytes) -> Path:
    folder = tmp_path / "pkg"
    folder.mkdir()
    (folder / ".SRCINFO").write_text(
        "pkgbase = pkg\n"
        f"\tsource = {name}::https://github.com/owner/proj/archive/{ref}.tar.gz\n"
        "\tsource = https://example.org/other.tar.gz\n"
        f"\tsha512sums = {hashlib.sha512(data).hexdigest()}\n\tsha512sums = SKIP\n"
        f"\tb2sums = {hashlib.blake2b(data).hexdigest()}\n\tb2sums = SKIP\n"
        "\npkgname = pkg\n"
    )
    return folder


@pytest.fixture(autouse=True)
def no_srcdest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "configured_srcdest", lambda: None)


def refused(_archive: sources.Archive, _target: Path) -> str:
    return "The requested URL returned error: 429"


def test_archives_and_prefixes(tmp_path: Path) -> None:
    folder = package(tmp_path, "refs/tags/v1.2", "proj-1.2.tar.gz", b"data")
    [archive] = sources.archives(Srcinfo.load(folder))
    assert (archive.owner, archive.repo, archive.ref, archive.name) == (
        "owner",
        "proj",
        "refs/tags/v1.2",
        "proj-1.2.tar.gz",
    )
    assert set(archive.checksums) == {"sha512sums", "b2sums"}
    assert archive.prefixes() == ["proj-v1.2", "proj-1.2"]


@pytest.mark.parametrize(("ref", "prefix"), [("COMMIT", "proj-COMMIT"), ("refs/tags/v1.2", "proj-1.2")])
def test_rebuilt_when_refused(tmp_path: Path, upstream: Path, ref: str, prefix: str) -> None:
    commit = git(upstream, "rev-parse", "HEAD").strip()
    ref, prefix = ref.replace("COMMIT", commit), prefix.replace("COMMIT", commit)
    data = archive_of(upstream, prefix)
    folder = package(tmp_path, ref, "proj.tar.gz", data)
    assert sources.fetch(folder, refused, lambda _archive: str(upstream)) == ["proj.tar.gz"]
    assert (folder / "proj.tar.gz").read_bytes() == data
    assert sorted(p.name for p in folder.iterdir()) == [".SRCINFO", "proj.tar.gz"]


def test_downloaded_or_present(tmp_path: Path) -> None:
    folder = package(tmp_path, "v1.2", "proj.tar.gz", b"data")

    def downloaded(_archive: sources.Archive, target: Path) -> str:
        target.write_bytes(b"data")
        return ""

    assert sources.fetch(folder, downloaded) == []
    assert (folder / "proj.tar.gz").read_bytes() == b"data"
    # Present already: neither downloaded nor rebuilt
    assert sources.fetch(folder, refused, lambda _archive: "/nonexistent") == []


def test_mismatch(tmp_path: Path, upstream: Path) -> None:
    folder = package(tmp_path, "v1.2", "proj.tar.gz", b"other data")
    with pytest.raises(sources.SourceError, match="checksums"):
        sources.fetch(folder, refused, lambda _archive: str(upstream))
    assert sorted(p.name for p in folder.iterdir()) == [".SRCINFO"]


def test_git_fails(tmp_path: Path) -> None:
    folder = package(tmp_path, "v1.2", "proj.tar.gz", b"data")
    with pytest.raises(sources.SourceError, match="git failed"):
        sources.fetch(folder, refused, lambda _archive: str(tmp_path / "missing"))
