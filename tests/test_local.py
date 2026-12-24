"""The packages of local/: comparing them with the AUR and removing them."""

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import aur, aurweb, local, maintainers, overrides, review
from pkgkiln.repo import Checkout
from pkgkiln.srcinfo import Srcinfo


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


AUR_PKGBUILD = """\
# Maintainer: Them <them@example.org>
# Contributor: Before <before at example dot org>

pkgname=tool
pkgver=1.0
pkgrel=3
pkgdesc='A tool'
arch=(any)
source=("git+https://example.org/tool.git#tag=1.0")
sha512sums=(SKIP)
"""
AUR_README = """\
### Other

| Package | Description | Version |
| --- | --- | --- |
| [zoo](https://aur.archlinux.org/packages/zoo) | A package | x |

### Not on the AUR

| Package | Description | Why |
| --- | --- | --- |
| [zed](local/zed) | x | y |
"""


@pytest.fixture
def importable(checkout: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fake AUR's repository of tool, and a registry to import it into."""
    templates = checkout.root / "templates" / "package"
    templates.mkdir(parents=True)
    for name in (".editorconfig", ".typos.toml"):
        (templates / name).write_text("")
    (templates / ".pre-commit-config.yaml").write_text(
        "repos:\n  - repo: local\n    hooks:\n      - id: always\n        always_run: true\n"
    )
    (templates.parent / "root-hooks.yaml").write_text("")
    (checkout.root / "README.md").write_text(AUR_README)
    (checkout.root / "maintainers.toml").write_text(
        '[us]\nuser = "us"\nname = "Us"\naddress = "us at example dot org"\n[names]\nus = "Us"\n'
    )
    git(checkout.root, "add", "-A")
    git(checkout.root, "commit", "-q", "-m", "templates")
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "master", str(work)], check=True)
    for key, value in (
        ("user.name", "Them"),
        ("user.email", "them@example.org"),
        ("commit.gpgsign", "false"),
    ):
        git(work, "config", key, value)
    (work / ".gitignore").write_text("tool/\nown.txt\n")
    for rel in ("2", "3"):
        (work / "PKGBUILD").write_text(AUR_PKGBUILD.replace("pkgrel=3", f"pkgrel={rel}"))
        srcinfo = subprocess.run(
            ["makepkg", "--printsrcinfo"], cwd=work, capture_output=True, text=True, check=True
        )
        (work / ".SRCINFO").write_text(srcinfo.stdout)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", f"1.0-{rel}")
    aur = tmp_path / "aur"
    aur.mkdir()
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(aur / "tool.git")], check=True)
    monkeypatch.setenv("PKGKILN_AUR", f"file://{aur}")
    monkeypatch.setenv("AUR_LOCATION", f"file://{aur}")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    record = {"Name": "tool-cli", "PackageBase": "tool", "Version": "1.0-3", "Maintainer": "them"}
    monkeypatch.setattr(aurweb, "info", lambda names: {"tool-cli": record} if "tool-cli" in names else {})
    monkeypatch.setattr(maintainers, "aur_info", lambda names: {"tool": record})
    monkeypatch.setattr(local, "arch_version", lambda name: None)
    return aur / "tool.git"


needs_makepkg = pytest.mark.skipif(shutil.which("makepkg") is None, reason="needs makepkg")


@needs_makepkg
def test_import_and_publish(checkout: Checkout, importable: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = checkout.root
    assert local.run_import(checkout, "tool-cli", no_review=True, dry_run=True) == 0
    assert not (root / "local" / "tool").exists()
    # No terminal to review it on
    assert local.run_import(checkout, "tool-cli", no_review=False, dry_run=False) == 1
    assert local.run_import(checkout, "tool-cli", no_review=True, dry_run=False) == 0
    package = root / "local" / "tool"
    assert git(root, "log", "-1", "--format=%s") == "local: add the AUR's tool packaging"
    assert (package / "PKGBUILD").read_text().splitlines()[:6] == [
        "# Maintainer: Us <us at example dot org>",
        "# Maintainer: Them <them at example dot org>",
        "# Contributor: Before <before at example dot org>",
        "# shellcheck disable=SC2034,SC2154",
        "# shellcheck shell=bash",
        "",
    ]
    assert Srcinfo.load(package).version() == "1.0-3.1"
    ignored = (package / ".gitignore").read_text().splitlines()
    assert ignored.count("tool/") == 1 and "own.txt" in ignored and "pkg/" in ignored
    assert (package / "LICENSES" / "0BSD.txt").read_text().startswith("Copyright Arch Linux Contributors")
    readme = (root / "README.md").read_text()
    assert readme.index("| [tool](local/tool) | A tool | TODO") < readme.index("| [zed]")
    # Once more: it's ours already
    assert local.run_import(checkout, "tool-cli", no_review=True, dry_run=False) == 1
    # Ours on the AUR now: published on top of the AUR's own commits, without a merge
    (package / "PKGBUILD").write_text((package / "PKGBUILD").read_text().replace("pkgrel=3.1", "pkgrel=4"))
    overrides.regenerate_srcinfo(package)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "upgpkg: tool 1.0-4")
    assert aur.run_publish(checkout, ["tool"], "Other", adopt=False, dry_run=False) == 0
    head = git(importable, "rev-parse", "master")
    split, problem = aur.split("tool")
    assert problem is None
    subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", head, split], check=True)
    assert git(root, "log", "--format=%s", split).splitlines()[-3:] == [
        "upgpkg: tool 1.0-4",
        "1.0-3",
        "1.0-2",
    ]
    git(root, "push", "-q", str(importable), f"{split}:refs/heads/master")


@needs_makepkg
def test_import_what_was_approved(
    checkout: Checkout, importable: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An earlier commit, with an edit made in the review."""
    edit = """\
diff --git a/PKGBUILD b/PKGBUILD
--- a/PKGBUILD
+++ b/PKGBUILD
@@ -6,3 +6,3 @@
 pkgrel=2
-pkgdesc='A tool'
+pkgdesc='A better tool'
 arch=(any)
"""
    earlier = git(importable, "rev-parse", "master^")
    monkeypatch.setattr(review, "interactive", lambda: True)
    monkeypatch.setattr(review, "review", lambda items: ({}, True))
    assert local.run_import(checkout, "tool-cli", no_review=False, dry_run=False) == 1
    assert not (checkout.root / "local" / "tool").exists()
    approval = review.Approval(earlier, edit)
    monkeypatch.setattr(review, "review", lambda items: ({items[0].base: approval}, False))
    assert local.run_import(checkout, "tool-cli", no_review=False, dry_run=False) == 0
    srcinfo = Srcinfo.load(checkout.root / "local" / "tool")
    assert (srcinfo.version(), srcinfo.pkgdesc()) == ("1.0-2.1", "A better tool")


def test_import_refuses(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(local, "require", lambda command, tools: None)
    monkeypatch.setattr(aurweb, "info", lambda names: {})
    assert local.run_import(checkout, "tool", no_review=True, dry_run=False) == 1
    record = {"Name": "tool", "PackageBase": "tool", "Version": "1-1"}
    monkeypatch.setattr(aurweb, "info", lambda names: {"tool": record})
    monkeypatch.setattr(local, "arch_version", lambda name: ("1-2", "extra"))
    assert local.run_import(checkout, "tool", no_review=True, dry_run=False) == 1
    err = capsys.readouterr().err
    assert "tool isn't on the AUR" in err and "pkgkiln-dev overrides add tool" in err


def test_credit_us(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(maintainers, "config", lambda: {"us": {"name": "Us", "address": "us at x dot org"}})
    pkgbuild = tmp_path / "PKGBUILD"
    pkgbuild.write_text(
        "# A note\n# Maintainer: Them <them@y.org>\n# Contributor: Us <old@x.org>\npkgname=x\n"
    )
    maintainers.credit_us(str(tmp_path), orphaned=True)
    assert pkgbuild.read_text().splitlines() == [
        "# Maintainer: Us <us at x dot org>",
        "# Contributor: Them <them at y dot org>",
        "# A note",
        "pkgname=x",
    ]
