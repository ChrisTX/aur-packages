"""The packages of local/: comparing them with the AUR and removing them."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from aur_packages import local, maintainers
from aur_packages.repo import Checkout


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


README = """\
| Package | Description |
| --- | --- |
| [zed](local/zed) | x |
| [other](https://aur.archlinux.org/packages/other) | y |
"""


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checkout:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "master")
    for key, value in (("user.name", "Us"), ("user.email", "us@example.org"), ("commit.gpgsign", "false")):
        git(root, "config", key, value)
    (root / "README.md").write_text(README)
    zed = root / "local" / "zed"
    zed.mkdir(parents=True)
    (zed / "PKGBUILD").write_text("pkgname=zed\n")
    (zed / ".SRCINFO").write_text("pkgbase = zed\n\tpkgver = 2\n\tpkgrel = 1.1\n\npkgname = zed\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    monkeypatch.chdir(root)
    return Checkout(root, root)


def on_aur(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    def aur_info(names: list[str]) -> dict[str, dict[str, Any]]:
        assert names == ["zed"]
        return {"zed": {"PackageBase": "zed", "Version": version}} if version else {}

    monkeypatch.setattr(maintainers, "aur_info", aur_info)


def test_status(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for theirs, expected in (("2-1", 0), ("2-2", 1), (None, 2)):
        assert local.local_status(checkout, "local/zed", theirs) == expected
    out = capsys.readouterr().out
    assert "zed                            2-1.1, the AUR has 2-2: the package of local/ can go" in out
    assert "not on the AUR" in out
    on_aur(monkeypatch, "2-1")
    assert local.run_check(checkout, []) == 0
    on_aur(monkeypatch, "2-2")
    assert local.run_check(checkout, []) == 1


def test_remove(checkout: Checkout, monkeypatch: pytest.MonkeyPatch) -> None:
    on_aur(monkeypatch, "2-1")
    assert local.run_remove(checkout, ["zed"], force=False, dry_run=False) == 1
    assert (checkout.root / "local" / "zed").exists()
    on_aur(monkeypatch, "2-2")
    assert local.run_remove(checkout, ["zed"], force=False, dry_run=True) == 0
    assert (checkout.root / "local" / "zed").exists()
    assert local.run_remove(checkout, ["zed"], force=False, dry_run=False) == 0
    assert not (checkout.root / "local" / "zed").exists()
    readme = (checkout.root / "README.md").read_text()
    assert "(local/zed)" not in readme
    assert "[other]" in readme
    assert git(checkout.root, "log", "-1", "--format=%s") == "local: drop zed, the AUR has 2-2"


def test_remove_cleans_ignored(checkout: Checkout, monkeypatch: pytest.MonkeyPatch) -> None:
    on_aur(monkeypatch, "2-2")
    zed = checkout.root / "local" / "zed"
    (zed / ".gitignore").write_text("*.log\nzed/\n")
    git(checkout.root, "add", "-A")
    git(checkout.root, "commit", "-q", "-m", "gitignore")
    (zed / "zed-2-1.1-x86_64-build.log").write_text("log\n")
    (zed / "zed").mkdir()
    (zed / "zed" / "HEAD").write_text("ref: refs/heads/master\n")
    (zed / "notes.txt").write_text("mine\n")
    assert local.run_remove(checkout, ["zed"], force=False, dry_run=False) == 1
    assert (zed / "zed-2-1.1-x86_64-build.log").exists()
    assert (zed / "PKGBUILD").exists()
    (zed / "notes.txt").unlink()
    assert local.run_remove(checkout, ["zed"], force=False, dry_run=False) == 0
    assert not zed.exists()
    assert git(checkout.root, "status", "--porcelain", "--ignored") == ""


def test_remove_forced(checkout: Checkout, monkeypatch: pytest.MonkeyPatch) -> None:
    on_aur(monkeypatch, None)
    assert local.run_remove(checkout, ["zed"], force=True, dry_run=False) == 0
    assert git(checkout.root, "log", "-1", "--format=%s") == "local: drop zed"
