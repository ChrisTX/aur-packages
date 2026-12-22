"""Resolving the dependencies of packages to build."""

from pathlib import Path
from typing import Any

import pytest

from pkgkiln import aurweb, registries, resolve
from pkgkiln.repo import Checkout

SRCINFO = {
    # app (ours) needs lib (ours) at least 2, virtual (only the AUR provides it) and glibc (Arch's)
    "app": "pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = lib>=2\n\tdepends = virtual\n"
    "\tdepends = glibc\n\tmakedepends = cmake\n\tcheckdepends = bats\n\npkgname = app\n",
    "lib": "pkgbase = lib\n\tpkgver = 2.1\n\tpkgrel = 1\n\tpkgdesc = lib\n\tdepends = aurdep\n\npkgname = lib\n",
}


def make_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> registries.Registries:
    """This checkout's packages app and lib, before the AUR's aurdep and prov (through a fake RPC)."""
    for folder, text in SRCINFO.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(text)
    aur = {
        "aurdep": {"Name": "aurdep", "Version": "1-1", "PackageBase": "aurdep", "Depends": ["nowhere"]},
        "prov": {
            "Name": "prov",
            "Version": "3-1",
            "PackageBase": "prov",
            "Provides": ["virtual"],
            "Depends": ["aurdep"],
        },
    }

    def call(path: str, data: Any = None) -> list[dict[str, Any]]:
        if path == "info":
            return [aur[name] for _, name in data if name in aur]
        return [aur["prov"]] if path == "search/virtual?by=provides" else []

    monkeypatch.setattr(aurweb, "call", call)
    monkeypatch.setattr(registries, "carch", lambda: "x86_64")
    return registries.Registries.default(Checkout(tmp_path, tmp_path))


@pytest.fixture
def chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> registries.Registries:
    return make_chain(tmp_path, monkeypatch)


def system(dependency: str) -> str | None:
    """Arch's repositories have glibc, cmake and bats."""
    name = registries.bare(dependency)
    return f"core/{name}" if name in {"glibc", "cmake", "bats"} else None


def test_resolve(chain: registries.Registries) -> None:
    plan = resolve.resolve(["app"], chain, system)
    assert plan.system == {"glibc": "core/glibc", "cmake": "core/cmake", "bats": "core/bats"}
    # aurdep before lib and prov, lib and prov before app; the provider's dependencies too
    assert plan.order == ["aurdep", "lib", "prov", "app"]
    assert plan.missing == {"nowhere": ["aurdep"]}
    assert {c.registry for c in plan.packages.values()} == {"ours", "aur"}
    # Without the checkdepends, bats isn't needed
    assert "bats" not in resolve.resolve(["app"], chain, system, checkdepends=False).system


def test_a_current_dependency_isnt_built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # kit runs downloader, whose build takes an SDK, as nwi-server-kit-git does steamdepotdownloader
    srcinfo = {
        "kit": "pkgbase = kit\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = downloader\n\npkgname = kit\n",
        "downloader": "pkgbase = downloader\n\tpkgver = 1\n\tpkgrel = 1\n\tmakedepends = sdk\n"
        "\tcheckdepends = tester\n\tdepends = runtime\n\npkgname = downloader\n",
        "sdk": "pkgbase = sdk\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = sdk\n",
        "runtime": "pkgbase = runtime\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = runtime\n",
    }
    for folder, text in srcinfo.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(text)
    monkeypatch.setattr(aurweb, "call", lambda path, data=None: [])
    monkeypatch.setattr(registries, "carch", lambda: "x86_64")
    chain = registries.Registries.default(Checkout(tmp_path, tmp_path))

    def planned(*targets: str) -> resolve.Plan:
        return resolve.resolve(targets, chain, system, current=lambda c: c.name == "downloader")

    # What it runs with is still looked at, as the repository may lack it
    assert set(planned("kit").packages) == {"kit", "downloader", "runtime"}
    assert planned("kit").missing == {}
    # A target is built, current or not
    assert "sdk" in planned("kit", "downloader").packages
    assert planned("downloader").missing == {"tester": ["downloader"]}
    # Why each is there, up to the target
    assert planned("kit").why("runtime") == "needed to run downloader, to run kit"
    assert planned("downloader").why("sdk") == "needed to build downloader"
    assert planned("kit").why("kit") == ""


def test_versions_and_providers(chain: registries.Registries) -> None:
    lib = chain.lookup(["lib"])["lib"]
    assert resolve.candidate_satisfies(lib, "lib>=2") and not resolve.candidate_satisfies(lib, "lib>3")
    prov = chain.lookup(["prov"])["prov"]
    # An unversioned provides only satisfies an unversioned dependency
    assert resolve.candidate_satisfies(prov, "virtual")
    assert not resolve.candidate_satisfies(prov, "virtual>=1")
    assert resolve.satisfies("1:1.0-1", "x>2.0") and resolve.satisfies("2-1", "x=2-1")


def test_unknown_target(chain: registries.Registries) -> None:
    assert resolve.resolve(["nope"], chain, system).missing == {"nope": ["(target)"]}


def test_dependants(chain: registries.Registries) -> None:
    candidates = chain.lookup(["app", "lib", "aurdep"]).values()
    assert resolve.dependants("lib", candidates) == ["app"]
    assert resolve.dependants("aurdep", candidates) == ["lib"]


def test_a_provider_the_repository_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # module needs shell, which shell is called and shell-lts provides, as powershell-lts does
    srcinfo = {
        "module": "pkgbase = module\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = shell\n\npkgname = module\n",
        "shell": "pkgbase = shell\n\tpkgver = 2\n\tpkgrel = 1\n\npkgname = shell\n",
        "shell-lts": "pkgbase = shell-lts\n\tpkgver = 1\n\tpkgrel = 1\n\tprovides = shell=1\n\npkgname = shell-lts\n",
    }
    for folder, text in srcinfo.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(text)
    monkeypatch.setattr(aurweb, "call", lambda path, data=None: [])
    monkeypatch.setattr(registries, "carch", lambda: "x86_64")
    chain = registries.Registries.default(Checkout(tmp_path, tmp_path))
    # The package named like it, without a repository that has another provider
    assert set(resolve.resolve(["module"], chain, system).packages) == {"module", "shell"}
    # The repository's own provider
    assert set(resolve.resolve(["module"], chain, system, repository={"shell-lts"}).packages) == {
        "module",
        "shell-lts",
    }
    # A target that provides it
    assert set(resolve.resolve(["shell-lts", "module"], chain, system).packages) == {"module", "shell-lts"}
    # A repository that has both keeps the one named like it
    assert "shell" in resolve.resolve(["module"], chain, system, repository={"shell", "shell-lts"}).packages


def test_a_constraint_with_an_epoch() -> None:
    """The colon of an epoch isn't the one before an optional dependency's description."""
    assert resolve.satisfies("1:0.1.35rc3-2", "lua-resty-core<1:0.1.36rc1")
    assert resolve.satisfies("1:0.1.35rc3-2", "lua-resty-core>=1:0.1.35rc3")
    assert not resolve.satisfies("0.1.35rc3-2", "lua-resty-core>=1:0.1.35rc3")
    assert resolve.satisfies("2.0-1", "git>=2: for git sources")
