"""The VCS sources and their remotes."""

import subprocess
from pathlib import Path

from aur_packages import vcs
from aur_packages.srcinfo import Srcinfo


def srcinfo(pkgver: str, *sources: str) -> Srcinfo:
    lines = [f"pkgbase = x\n\tpkgver = {pkgver}\n\tpkgrel = 1"] + [f"\tsource = {s}" for s in sources]
    return Srcinfo.parse("\n".join(lines) + "\n\npkgname = x\n")


def test_sources() -> None:
    found = vcs.sources(
        srcinfo(
            "1",
            "tool::git+https://example.org/tool.git#branch=dev?signed",
            "git+https://example.org/lib.git#tag=v1",
            "hg+https://example.org/repo",
            "https://example.org/file.tar.gz",
        )
    )
    assert found == [
        vcs.VcsSource("git", "https://example.org/tool.git", "branch=dev"),
        vcs.VcsSource("git", "https://example.org/lib.git", "tag=v1"),
        vcs.VcsSource("hg", "https://example.org/repo"),
    ]
    assert found[1].pinned and not found[0].pinned
    assert found[0].key == "https://example.org/tool.git#branch=dev"


def test_remote_revision_of_git(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=a",
            "-c",
            "user.email=a@b",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        check=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert vcs.remote_revision(vcs.VcsSource("git", str(repo))) == head
    assert vcs.remote_revision(vcs.VcsSource("git", str(repo), "branch=main")) == head
    assert vcs.remote_revision(vcs.VcsSource("git", str(repo), "branch=nope")) is None
    assert vcs.remote_revision(vcs.VcsSource("git", str(repo), "commit=abc")) is None
    assert vcs.remote_revision(vcs.VcsSource("git", str(tmp_path / "missing"))) is None


def test_moved() -> None:
    packages = {
        "recorded-git": srcinfo("1", "git+https://a"),
        "described-git": srcinfo("2.2.r84.g5b0aa72", "git+https://b"),
        "current-git": srcinfo("3.r1.gabcdef1", "git+https://c"),
        "unknown-git": srcinfo("1", "git+https://d"),
        "pinned-git": srcinfo("1", "git+https://e#tag=v1"),
        # Only the main source counts, not the submodules after it; not a package without the suffix
        "sub-git": srcinfo("1.r1.g1234567", "git+https://f", "git+https://submodule"),
        "release": srcinfo("1", "release.tar.gz", "git+https://submodule"),
    }
    remotes = {
        "https://a": "new",
        "https://b": "1111111",
        "https://c": "abcdef1234",
        "https://d": "dddd",
        "https://f": "1234567ab",
        "https://submodule": "moved",
    }
    found = vcs.moved(
        packages, {"recorded-git": {"https://a": "old"}}, lambda source: remotes.get(source.url)
    )
    assert [(m.base, m.built, m.remote) for m in found] == [
        ("recorded-git", "old", "new"),
        ("described-git", "5b0aa72", "1111111"),
        ("unknown-git", "", "dddd"),
    ]


def test_record() -> None:
    recorded: dict[str, dict[str, str]] = {}
    vcs.record(recorded, "x", [(vcs.VcsSource("git", "https://a", "branch=dev"), "abc")])
    assert recorded == {"x": {"https://a#branch=dev": "abc"}}
