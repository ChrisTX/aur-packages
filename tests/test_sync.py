"""sync's plan: what to build, and what goes when a package is left out."""

import subprocess
from pathlib import Path

import pytest

from aur_packages import aurweb, sync, unneeded
from aur_packages.registries import Registries
from aur_packages.repostate import RepoState
from tests.test_resolve import make_chain, system


def entries(**versions: str) -> dict[str, unneeded.Entry]:
    found = {}
    for name, version in versions.items():
        entry = unneeded.parse_desc(f"%NAME%\n{name}\n\n%VERSION%\n{version}\n")
        found[entry.name] = entry
    return found


@pytest.fixture
def chain_and_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Registries, RepoState]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return make_chain(tmp_path, monkeypatch), RepoState.load("aur")


def test_plan(chain_and_state: tuple[Registries, RepoState]) -> None:
    chain, state = chain_and_state
    # app is older in the repository, lib and aurdep current, prov (needed by app) missing; gone isn't anywhere
    repo = entries(app="0.9-1", lib="2.1-1", aurdep="1-1", gone="1-1")
    result = sync.plan(repo, state, chain, system, remote=lambda source: None)
    # aurdep needs nowhere, which nothing satisfies
    assert result.missing == {"nowhere": ["aurdep"]}
    assert result.gone == ["gone"]
    assert result.reasons == {"app": "0.9-1 -> 1-1", "prov": "needed, not in the repository"}
    assert result.order == ["prov", "app"]
    # Up to date: nothing to build
    current = sync.plan(entries(app="1-1", lib="2.1-1"), state, chain, system, remote=lambda source: None)
    assert current.order == [] and current.reasons == {}


def test_requested_packages_are_new(chain_and_state: tuple[Registries, RepoState]) -> None:
    chain, state = chain_and_state
    result = sync.plan(entries(), state, chain, system, ["lib"], remote=lambda source: None)
    assert result.reasons["lib"] == "new"
    assert result.order[-1] == "lib" and "aurdep" in result.order


def test_without(chain_and_state: tuple[Registries, RepoState]) -> None:
    chain, state = chain_and_state
    result = sync.plan(entries(), state, chain, system, ["app"], remote=lambda source: None)
    assert set(result.order) == {"aurdep", "lib", "prov", "app"}
    # aurdep turned down: lib, prov and app need it, so they go too
    assert sync.without(result, {"aurdep"}) == {"aurdep", "lib", "prov", "app"}
    # prov turned down: app needs it; lib and aurdep stay
    assert sync.without(result, {"prov"}) == {"prov", "app"}


def test_vcs_packages_with_new_commits(
    chain_and_state: tuple[Registries, RepoState], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chain, state = chain_and_state
    record = {"Name": "tool-git", "Version": "1.r1.gaaaaaaa-1", "PackageBase": "tool-git"}
    monkeypatch.setattr(
        aurweb,
        "call",
        lambda path, data=None: [record] if path == "info" and ("arg[]", "tool-git") in data else [],
    )
    clone = tmp_path / "clone"
    clone.mkdir()
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / ".SRCINFO").write_text(
        "pkgbase = tool-git\n\tpkgver = 1.r1.gaaaaaaa\n\tpkgrel = 1\n\tsource = git+https://example.org/tool\n\npkgname = tool-git\n"
    )
    subprocess.run(["git", "-C", str(clone), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=a",
            "-c",
            "user.email=a@b",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "x",
        ],
        check=True,
    )
    repo = entries(**{"tool-git": "1.r1.gaaaaaaa-1"})
    result = sync.plan(
        repo, state, chain, system, clone_of=lambda base: clone, remote=lambda source: "bbbbbbbbbb"
    )
    assert result.reasons == {"tool-git": "new commits (bbbbbbbbbb)"}
    assert result.moved["tool-git"].built == "aaaaaaa"
    current = sync.plan(
        repo, state, chain, system, clone_of=lambda base: clone, remote=lambda source: "aaaaaaa123"
    )
    assert current.reasons == {}
