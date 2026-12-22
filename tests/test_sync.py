"""sync's plan: what to build, and what goes when a package is left out."""

import subprocess
from pathlib import Path

import pytest

from pkgkiln import approvals, aurweb, pins, sync, unneeded
from pkgkiln.registries import Registries
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState
from pkgkiln.review import Approval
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
    assert result.reasons == {
        "app": "0.9-1 -> 1-1",
        "prov": "needed to run app (virtual); not in the repository",
    }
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
    steps: list[str] = []
    result = sync.plan(
        repo,
        state,
        chain,
        system,
        clone_of=lambda base: clone,
        remote=lambda source: "bbbbbbbbbb",
        progress=steps.append,
    )
    assert result.reasons == {"tool-git": "new commits (bbbbbbbbbb)"}
    # What takes a while is said: an AUR clone to fetch, the remotes to ask
    assert steps == [
        "Looking up 1 package in the registries",
        "Fetching the AUR's clones of 1 VCS package",
        "Asking the remotes of 1 VCS package for new commits",
    ]
    assert result.moved["tool-git"].built == "aaaaaaa"
    current = sync.plan(
        repo, state, chain, system, clone_of=lambda base: clone, remote=lambda source: "aaaaaaa123"
    )
    assert current.reasons == {}


def test_upgrade_in_a_worktree_and_its_patch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "checkout"
    for folder in ("tool", "other"):
        (root / folder).mkdir(parents=True)
        (root / folder / "PKGBUILD").write_text(f"pkgname={folder}\npkgver=1\n")
        (root / folder / ".SRCINFO").write_text(
            f"pkgbase = {folder}\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = {folder}\n"
        )
        (root / folder / ".nvchecker.toml").write_text(f"[{folder}]\nsource = 'manual'\nmanual = '2'\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=a",
            "-c",
            "user.email=a@b",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
    )
    checkout = Checkout(root, root)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    def run_upgrade(worktree: Checkout, folders: list[str]) -> int:
        # What upgrade does to an outdated package: its version, here only tool's
        for name in ("PKGBUILD", ".SRCINFO"):
            path = worktree.root / "tool" / name
            path.write_text(
                path.read_text().replace("pkgver=1", "pkgver=2").replace("pkgver = 1", "pkgver = 2")
            )
        return 0

    monkeypatch.setattr(pins, "run_upgrade", run_upgrade)
    repo = entries(tool="1-1", other="1-1")
    assert sync.our_folders(checkout, repo) == ["other", "tool"]
    worktree, upgraded = sync.upgrade_in_worktree(checkout, ["other", "tool"])
    assert worktree.root == tmp_path / "cache" / "pkgkiln" / "upgrades" and upgraded == ["tool"]
    # The checkout itself is untouched
    assert "pkgver=1" in (root / "tool" / "PKGBUILD").read_text()
    [patch] = sync.write_patches(worktree, upgraded, "aur")
    assert patch == tmp_path / "state" / "pkgkiln" / "repos" / "aur" / "patches" / "tool-2-1.patch"
    sync.remove_worktree(checkout, worktree.root)
    assert not worktree.root.exists()
    # The patch applies in the checkout
    subprocess.run(["git", "-C", str(root), "apply", str(patch)], check=True)
    assert "pkgver=2" in (root / "tool" / "PKGBUILD").read_text()


def test_added_bases() -> None:
    def entry(name: str, version: str, builddate: int = 1, base: str = "") -> unneeded.Entry:
        text = (
            f"%NAME%\n{name}\n\n%BASE%\n{base or name}\n\n%VERSION%\n{version}\n\n%BUILDDATE%\n{builddate}\n"
        )
        return unneeded.parse_desc(text)

    before = {e.name: e for e in (entry("same", "1-1"), entry("old", "1-1"), entry("vcs-git", "1.r1-1"))}
    after = {
        e.name: e
        for e in (
            entry("same", "1-1"),
            entry("old", "2-1"),
            # a VCS package built again at the same pkgver
            entry("vcs-git", "1.r1-1", builddate=2),
            entry("new-lib", "1-1", base="new"),
        )
    }
    assert sync.added_bases(before, after) == {"old", "vcs-git", "new"}


def test_rebuilds_in_the_plan(chain_and_state: tuple[Registries, RepoState]) -> None:
    chain, state = chain_and_state
    # The repository has lib older than the registry; app's build takes lib in (makedepends)
    repo = entries(app="1-1", lib="2.0-1", aurdep="1-1")
    repo["app"].makedepends = ["lib"]
    result = sync.plan(repo, state, chain, system, remote=lambda source: None, rebuilds={})
    assert result.reasons["lib"] == "2.0-1 -> 2.1-1"
    assert result.reasons["app"] == "rebuild: takes in lib, which this run upgrades"
    # A rebuild that rebuild.due found, and none without rebuilds
    current = entries(app="1-1", lib="2.1-1", aurdep="1-1")
    found = sync.plan(
        current, state, chain, system, remote=lambda source: None, rebuilds={"app": "built against x"}
    )
    # app's rebuild, with what it needs that the repository lacks (prov, for virtual)
    assert found.reasons["app"] == "rebuild: built against x" and "lib" not in found.reasons
    assert sync.plan(current, state, chain, system, remote=lambda source: None).reasons == {}


def test_prepare_only_as_the_build_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pkgkiln import build
    from pkgkiln import system as system_side

    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: repository))
    monkeypatch.setattr(sync, "read_database", lambda database: {})
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(system_side, "system_repository", lambda name: True)
    monkeypatch.setattr(system_side, "running_as_build_user", lambda: False)
    checkout = Checkout(tmp_path, tmp_path)
    assert sync.run_sync(checkout, [], build.Build(), prepare=True) == 2
    assert "runs as the build user" in capsys.readouterr().err


def test_write_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import json

    from pkgkiln import system as system_side
    from tests.test_repodb import package_file

    monkeypatch.setattr(system_side, "STAGING", tmp_path / "staging")
    staged = tmp_path / "staging" / "aur"
    staged.mkdir(parents=True)
    package_file(staged, "app", "1-1")
    result = sync.SyncPlan()
    result.order = ["app", "aurpkg"]
    result.reasons = {"app": "0.9-1 -> 1-1", "aurpkg": "new"}
    path = sync.write_summary("aur", result, ["aurpkg"], 0)
    summary = json.loads(path.read_text())
    assert path == tmp_path / "staging" / "aur.json"
    assert summary["ready"] == ["app-1-1-x86_64.pkg.tar.zst"] and summary["waiting"] == ["aurpkg"]
    assert summary["planned"] == {"app": "0.9-1 -> 1-1", "aurpkg": "new"} and not summary["failed"]


def test_reviewed_again(chain_and_state: tuple[Registries, RepoState]) -> None:
    chain, state = chain_and_state
    repo = entries(app="1-1", lib="2.1-1", aurdep="1-1")
    assert sync.reviewable([], repo, chain).startswith("sync --review needs")
    assert "Not in the repository" in sync.reviewable(["nope"], repo, chain)
    assert "in your checkout: lib" in sync.reviewable(["lib", "aurdep"], repo, chain)
    assert sync.reviewable(["aurdep"], repo, chain) == ""

    def planned(again: bool) -> sync.SyncPlan:
        return sync.plan(repo, state, chain, system, ["aurdep"], remote=lambda source: None, again=again)

    # Current in the repository: only planned to review it again
    assert planned(False).order == []
    result = planned(True)
    assert result.reasons == {"aurdep": sync.REVIEW_AGAIN}
    # Skipped, or approved as before: nothing to build; with an edit, or without the one it had, there is
    before = {"aurdep": {"commit": "a", "patch": "edit"}}
    assert sync.unchanged(result, {}, before) == {"aurdep"}
    assert sync.unchanged(result, {"aurdep": Approval("a", "edit")}, before) == {"aurdep"}
    assert sync.unchanged(result, {"aurdep": Approval("a", "other")}, before) == set()
    assert sync.unchanged(result, {"aurdep": Approval("a")}, before) == set()
    # A run that failed before it was built: the next one builds it
    state.reviewed["aurdep"] = {"commit": "a", "patch": "edit", "unbuilt": True}
    assert planned(False).reasons == {"aurdep": "your edit isn't built yet"}


def test_outdated_builds(
    chain_and_state: tuple[Registries, RepoState], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that waited for its publication while Arch Linux moved on is built again."""
    from pkgkiln import system as system_side
    from tests.test_repodb import package_file

    def nothing(dependency: str) -> str | None:
        return None

    chain, _ = chain_and_state
    monkeypatch.setattr(system_side, "STAGING", tmp_path / "staging")
    assert sync.outdated_builds("aur", {}, nothing, chain) == []
    staged = tmp_path / "staging" / "aur"
    staged.mkdir(parents=True)
    package_file(staged, "module", "1-1", depend=["nginx=1.30"])
    package_file(staged, "module-doc", "1-1", base=["module"])
    package_file(staged, "other", "1-1", depend=["module=1-1"])
    repo = entries(broken="1-1")
    repo["broken"].depends, repo["broken"].filename = ["nginx=1.29"], "broken.pkg.tar.zst"
    has = {"nginx=1.30": "extra/nginx"}
    assert sync.outdated_builds("aur", repo, has.get, chain) == []
    # Of the staged ones, those of its pkgbase
    assert sync.outdated_builds("aur", repo, nothing, chain) == ["module", "module-doc"]


def test_drop_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import system as system_side
    from tests.test_repodb import package_file

    monkeypatch.setattr(system_side, "STAGING", tmp_path)
    monkeypatch.setattr(system_side, "as_build_user", lambda command: command)
    approvals.drop_staged("aur", {"app"})
    staged = tmp_path / "aur"
    staged.mkdir()
    for name in ("app", "app-debug", "app-extra"):
        package_file(staged, name, "1-1")
    approvals.drop_staged("aur", {"app"})
    assert [path.name for path in staged.glob("*.pkg.tar.zst")] == ["app-extra-1-1-x86_64.pkg.tar.zst"]
