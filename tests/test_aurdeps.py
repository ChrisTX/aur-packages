"""The dependencies of a build that only the AUR has."""

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import aurdeps, aurweb, build, resolve, review, system, workcopy
from pkgkiln.registries import AurRegistry, Candidate, LocalRegistry, Registries, Registry
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState
from pkgkiln.unneeded import Entry


def test_choose() -> None:
    aur = {
        "xeus": {"Name": "xeus", "Version": "5.2.3-1", "Provides": []},
        "xeus3": {"Name": "xeus3", "Version": "3.2.0-2", "Provides": ["xeus=3.2.0"]},
        "xeus6": {"Name": "xeus6", "Version": "6.2.1-1", "Provides": ["xeus=6.2.1"]},
        "kokkos": {"Name": "kokkos", "Version": "5.3.1-1", "Provides": []},
    }

    def query(kind: str, names: Sequence[str], by: str | None) -> list[dict[str, Any]]:
        if kind == "search":
            assert by == "provides"
            return [
                r
                for r in aur.values()
                if r["Name"] in names or any(p.split("=")[0] in names for p in r["Provides"])
            ]
        return [aur[name] for name in names if name in aur]

    # The package of the name if its version fits, else the newest that provides one that does
    assert aurdeps.choose({"xeus": {">=6"}, "kokkos": set(), "xeus-zmq": set()}, query) == [
        "kokkos",
        "xeus6",
    ]
    assert aurdeps.choose({"xeus": {">=5"}}, query) == ["xeus"]
    assert aurdeps.choose({"xeus": {">=7"}, "nothing": set()}, query) == []


class Aur(Registry):
    """The AUR, with the packages given."""

    name = "aur"

    def __init__(self, *records: dict[str, Any]) -> None:
        self.packages = {r["Name"]: AurRegistry.candidate({"PackageBase": r["Name"], **r}) for r in records}

    def lookup(self, names: Any) -> dict[str, Candidate]:
        return {name: self.packages[name] for name in names if name in self.packages}

    def providers(self, name: str) -> list[Candidate]:
        return [c for c in self.packages.values() if any(p.split("=")[0] == name for p in c.provides)]


def test_cycle_builds_without_check() -> None:
    aur = Aur(
        {"Name": "celery", "Version": "1-1", "CheckDepends": ["pytest-celery"]},
        {"Name": "pytest-celery", "Version": "1-1", "Depends": ["celery"]},
    )
    result, checks = aurdeps.plan(["celery"], Registries([aur]), lambda _: None)
    assert result.order == ["celery"] and not checks
    result, checks = aurdeps.plan(["pytest-celery"], Registries([aur]), lambda _: None)
    assert result.order == ["celery", "pytest-celery"] and not checks
    lone = Aur({"Name": "lib", "Version": "1-1"}, {"Name": "app", "Version": "1-1", "Depends": ["lib"]})
    result, checks = aurdeps.plan(["app"], Registries([lone]), lambda _: None)
    assert result.order == ["lib", "app"] and checks


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checkout:
    """app of ours needs lasso and sdk (provided), only in the AUR; lasso needs lib of ours."""

    def package(name: str, *needs: str) -> None:
        folder = tmp_path / "packages" / "aur" / name
        folder.mkdir(parents=True)
        depends = "".join(f"\tdepends = {need}\n" for need in needs)
        (folder / ".SRCINFO").write_text(
            f"pkgbase = {name}\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n{depends}\npkgname = {name}\n"
        )
        (folder / "PKGBUILD").touch()

    package("lib")
    package("app", "lasso>=2", "sdk", "glibc")
    aur = Aur(
        {"Name": "lasso", "Version": "2-1", "Depends": ["lib", "xmlsec"], "Maintainer": "somebody"},
        {"Name": "xmlsec", "Version": "1-1", "Provides": ["sdk"], "Depends": ["glibc"]},
    )
    checkout = Checkout(tmp_path, tmp_path)
    chain = Registries([LocalRegistry("ours", checkout), aur])
    monkeypatch.setattr(Registries, "default", classmethod(lambda cls, _: chain))
    monkeypatch.setattr(
        resolve, "system_satisfier", lambda: lambda dep: "core/glibc" if dep == "glibc" else None
    )

    def query(names: Any) -> dict[str, dict[str, Any]]:
        return {name: c.record for name, c in aur.lookup(names).items()}

    monkeypatch.setattr(aurweb, "info", query)
    monkeypatch.setattr(aurdeps, "fetch", lambda base, mirror: tmp_path / "clones" / base)
    monkeypatch.setattr(workcopy, "checkout", lambda *_, **__: None)
    monkeypatch.setattr(system, "running_as_build_user", lambda: False)
    monkeypatch.setattr(
        aurdeps, "approve", lambda packages, reasons, clones, _: {b: review.Approval("abc") for b in clones}
    )
    return checkout


def test_prepend(world: Checkout, tmp_path: Path) -> None:
    packages = ["packages/aur/app"]
    folders, nocheck = aurdeps.prepend(world, build.Build(), packages, ["lasso", "sdk"], tmp_path)
    # In order, with the one of ours that the AUR's needs, and what one of them provides
    clones = tmp_path / "clones"
    assert packages == [
        "packages/aur/lib",
        str(clones / "xmlsec"),
        str(clones / "lasso"),
        "packages/aur/app",
    ]
    assert set(folders) == {clones / "lasso", clones / "xmlsec"} and not nocheck


def test_prepend_says_what_is_missing(world: Checkout, tmp_path: Path) -> None:
    packages = ["packages/aur/app"]
    with pytest.raises(build.BuildError, match="other is neither in the repositories"):
        aurdeps.prepend(world, build.Build(), packages, ["lasso", "other"], tmp_path)
    assert packages == ["packages/aur/app"]


def test_prepend_plans_only(
    world: Checkout, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    packages = ["packages/aur/app"]
    aurdeps.prepend(world, build.Build(dry_run=True), packages, ["lasso", "sdk"], tmp_path)
    assert packages == ["packages/aur/app"]
    output = capsys.readouterr().out
    assert "# lasso 2-1 from the AUR, needed by app, reviewed and built first" in output
    # The build user has nobody to ask
    monkeypatch.setattr(system, "running_as_build_user", lambda: True)
    with pytest.raises(build.BuildError, match="pkgkiln sync .*lasso"):
        aurdeps.prepend(world, build.Build(), packages, ["lasso", "sdk"], tmp_path)


def test_prepend_takes_what_is_there(
    world: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def entry(name: str, version: str) -> Entry:
        return Entry(name=name, base=name, version=version)

    there = {"lasso": entry("lasso", "2-1"), "sdk": entry("sdk", "1-1")}
    monkeypatch.setattr(aurdeps, "entries", lambda database: there if database.name == "aur.db" else {})
    packages = ["packages/aur/app"]
    settings = build.Build(system=("aur", tmp_path))
    assert aurdeps.prepend(world, settings, packages, ["lasso", "sdk"], tmp_path) == ([], set())
    assert packages == ["packages/aur/app"]
    # But not in a version that doesn't satisfy
    there["lasso"] = entry("lasso", "1-1")
    aurdeps.prepend(world, settings, packages, ["lasso", "sdk"], tmp_path)
    assert str(tmp_path / "clones" / "lasso") in packages


def test_approve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The repository's approval of the fetched commit counts; without one it asks, or fails."""
    clone = tmp_path / "lasso"

    def git(*arguments: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false")
        command = ["git", "-C", str(clone), *identity, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    clone.mkdir()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "1")
    head = git("rev-parse", "HEAD")
    record = {"Name": "lasso", "PackageBase": "lasso", "Version": "2-1", "Maintainer": "somebody"}
    packages = {"lasso": AurRegistry.candidate(record)}
    state = type("State", (), {"reviewed": {"lasso": {"commit": head, "patch": "edit"}}})()
    monkeypatch.setattr(
        build.SystemRepo, "find", lambda: build.SystemRepo("aur", tmp_path, tmp_path / "aur.db")
    )
    monkeypatch.setattr(RepoState, "load", lambda _: state)
    monkeypatch.setattr(review, "interactive", lambda: False)
    arguments = (packages, {"lasso": "needed by app"}, {"lasso": clone})
    assert aurdeps.approve(*arguments, False) == {"lasso": review.Approval(head, "edit")}
    state.reviewed = {}
    with pytest.raises(build.BuildError, match="to review first.*lasso"):
        aurdeps.approve(*arguments, False)
    assert aurdeps.approve(*arguments, True) == {"lasso": review.Approval(head)}
    # Skipped in the review, it's still needed
    monkeypatch.setattr(review, "interactive", lambda: True)
    monkeypatch.setattr(review, "review", lambda items, record: ({}, False))
    with pytest.raises(build.BuildError, match="not approved, but needed: lasso"):
        aurdeps.approve(*arguments, False)
