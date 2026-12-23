"""info, depends and fetch."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import lookup, resolve
from pkgkiln.registries import LocalRegistry
from pkgkiln.repo import Checkout
from pkgkiln.system import IN_FOLDER
from tests.test_resolve import make_chain, system


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checkout:
    local = make_chain(tmp_path, monkeypatch).registries[0]
    assert isinstance(local, LocalRegistry)
    monkeypatch.setattr(resolve, "system_satisfier", lambda: system)
    return local.checkout


def test_info(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert lookup.run_info(checkout, ["lib", "prov", "nope"]) == 1
    out, err = capsys.readouterr()
    assert "ours/lib 2.1-1" in out and "    depends: aurdep" in out
    assert "aur/prov 3-1" in out and "maintainer: orphaned" in out
    assert "nope: in no registry" in err
    assert lookup.run_info(checkout, []) == 2


def test_depends(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    # aurdep needs nowhere, which nothing satisfies
    assert lookup.run_depends(checkout, ["app"], graph=False, reverse=False) == 1
    out, err = capsys.readouterr()
    assert out.splitlines() == ["aur/aurdep 1-1", "ours/lib 2.1-1", "aur/prov 3-1", "ours/app 1-1"]
    assert "glibc: core/glibc" in err and "Nothing satisfies nowhere (needed by aurdep)" in err
    assert lookup.run_depends(checkout, ["app"], graph=True, reverse=False) == 1
    assert '  "lib" -> "app";' in capsys.readouterr().out
    assert lookup.run_depends(checkout, ["lib"], graph=False, reverse=True) == 0
    assert capsys.readouterr().out == "lib: app\n"


def test_fetch(checkout: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    commands: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("AUR_FETCH_USE_MIRROR", raising=False)
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    monkeypatch.setattr(lookup, "for_build_user", lambda: False)
    assert lookup.run_fetch(checkout, ["aurdep", "lib"]) == 0
    target = tmp_path / "data" / "pkgkiln" / "aur" / "aurdep"
    assert commands == [["git", "clone", "--quiet", "https://aur.archlinux.org/aurdep.git", str(target)]]
    # From the mirror, a branch per pkgbase; a clone that's there is fetched
    monkeypatch.setenv("AUR_FETCH_USE_MIRROR", "1")
    assert lookup.fetch("aurdep", mirror=True) == target
    assert commands[-1][-4:] == ["--branch", "aurdep", lookup.MIRROR, str(target)]
    (target / ".git").mkdir(parents=True)
    lookup.fetch("aurdep", mirror=True)
    assert commands[-1] == [
        "git",
        "-c",
        f"safe.directory={target}",
        "-C",
        str(target),
        "fetch",
        "--quiet",
        "origin",
    ]
    # For a repository that belongs to root: in the build user's folder, as it
    lookup.fetch("other", mirror=False, build_user=True)
    assert commands[-1] == [
        "sudo", "-u", "pkgkiln", "--",
        "sh", "-c", IN_FOLDER, "/var/lib/pkgkiln/home",
        "git", "clone", "--quiet", "https://aur.archlinux.org/other.git", "/var/lib/pkgkiln/aur/other",
    ]  # fmt: skip
