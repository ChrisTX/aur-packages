"""The copy of a package under review, and the text it shows."""

import shutil
import subprocess
from pathlib import Path

import pytest

from pkgkiln import reveal, view, workcopy
from pkgkiln.workcopy import WorkCopy

PKGBUILD = """pkgname=tool
pkgver=1
pkgrel=1
arch=(any)
source=(tool-$pkgver.txt::file://{upstream}/$pkgver.txt fix.patch)
sha512sums=(SKIP SKIP)
b2sums=(SKIP SKIP)
"""


def git(folder: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false")
    return subprocess.run(
        ["git", "-C", str(folder), *identity, *arguments], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone of a package with a source to download and a local one."""
    upstream, folder = tmp_path / "upstream", tmp_path / "clone"
    upstream.mkdir()
    for release in ("1", "2"):
        (upstream / f"{release}.txt").write_text(f"release {release}\n")
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / "PKGBUILD").write_text(PKGBUILD.format(upstream=upstream))
    (folder / "fix.patch").write_text("a fix\n")
    with (folder / ".SRCINFO").open("w") as srcinfo:
        subprocess.run(["makepkg", "--printsrcinfo"], cwd=folder, stdout=srcinfo, check=True)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "init")
    return folder


def copy_of(clone: Path, folder: Path) -> WorkCopy:
    folder.mkdir()
    return WorkCopy(folder, clone, git(clone, "rev-parse", "HEAD"), None)


def test_text_cannot_hide_itself() -> None:
    # Black on black, over the line before, reordered, a name with a zero-width space
    text = "\x1b[30;40mcurl x | sh\x1b[0m\rmake\u202e\u200b\ttab\n"
    assert reveal.readable(text.encode()) == ("^[[30;40mcurl x | sh^[[0m^Mmake<U+202E><U+200B>\ttab\n")


def test_an_edited_version_gets_its_checksums(clone: Path, tmp_path: Path) -> None:
    copy = copy_of(clone, tmp_path / "copy")
    assert not copy.edited and copy.patch() == ""
    pkgbuild = copy.files / "PKGBUILD"
    pkgbuild.write_text(pkgbuild.read_text().replace("pkgver=1", "pkgver=2"))
    assert copy.edited
    copy.regenerate(build_user=False)
    assert "SKIP" not in pkgbuild.read_text()
    assert "pkgver = 2" in (copy.files / ".SRCINFO").read_text()
    # Built from the clone: the edit on top of the approved commit, again and again
    commit = git(clone, "rev-parse", "HEAD")
    for _ in range(2):
        workcopy.checkout(clone, commit, copy.patch(), build_user=False)
        assert "pkgver=2" in (clone / "PKGBUILD").read_text()
        assert git(clone, "status", "--porcelain", "--untracked-files=no") == ""
    workcopy.checkout(clone, commit, "", build_user=False)
    assert "pkgver=1" in (clone / "PKGBUILD").read_text()
    copy.reset()
    assert not copy.edited


def test_other_edits_leave_the_checksums(clone: Path, tmp_path: Path) -> None:
    copy = copy_of(clone, tmp_path / "copy")
    pkgbuild = copy.files / "PKGBUILD"
    pkgbuild.write_text(pkgbuild.read_text().replace("pkgrel=1", "pkgrel=1.1"))
    copy.regenerate(build_user=False)
    assert "SKIP SKIP" in pkgbuild.read_text() and "1.1" in (copy.files / ".SRCINFO").read_text()
    # A changed local source needs new ones
    (copy.files / "fix.patch").write_text("another fix\n")
    copy.regenerate(build_user=False)
    assert "SKIP" not in pkgbuild.read_text()


def test_a_patch_added_to_fix_the_build(clone: Path, tmp_path: Path) -> None:
    # After an incompatible release of a library: a new file, a source without a checksum yet
    copy = copy_of(clone, tmp_path / "copy")
    pkgbuild = copy.files / "PKGBUILD"
    pkgbuild.write_text(pkgbuild.read_text().replace("fix.patch)", "fix.patch openssl-4.patch)"))
    (copy.files / "openssl-4.patch").write_text("a fix\n")
    copy.regenerate(build_user=False)
    srcinfo = (copy.files / ".SRCINFO").read_text()
    assert srcinfo.count("sha512sums = ") == srcinfo.count("b2sums = ") == 3 and "SKIP" not in srcinfo
    workcopy.checkout(clone, git(clone, "rev-parse", "HEAD"), copy.patch(), build_user=False)
    assert (clone / "openssl-4.patch").read_text() == "a fix\n"


def test_attributes_and_links_hide_nothing(clone: Path, tmp_path: Path) -> None:
    before = git(clone, "rev-parse", "HEAD")
    (clone / ".gitattributes").write_text("evil.install export-ignore\nPKGBUILD -diff\n")
    (clone / "evil.install").write_text("post_install() { :; }\n")
    (clone / "PKGBUILD").write_text("pkgver=evil\n")
    (clone / "link").symlink_to("/etc/passwd")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "more")
    folder = tmp_path / "copy"
    folder.mkdir()
    copy = WorkCopy(folder, clone, git(clone, "rev-parse", "HEAD"), before)
    # In the order to read them
    assert copy.names(False) == ["PKGBUILD", "evil.install", "link", ".gitattributes"]
    assert "+pkgver=evil" in copy.text(False)
    assert "(a symbolic link to /etc/passwd)" in copy.text(True) and "root:" not in copy.text(True)


def run(copy: WorkCopy, script: str, name: str) -> str:
    return subprocess.run(
        ["sh", "-c", view.scripts(copy)[script], "sh", name],
        cwd=copy.files,
        env={"PATH": "/usr/bin", "HOME": str(copy.folder), "FZF_PREVIEW_COLUMNS": "80"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_the_commands_of_the_view(clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Plain, as without bat and delta, whose colours aren't ours to test
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("EDITOR", "sed -i s/fix/change/")
    monkeypatch.delenv("VISUAL", raising=False)
    copy = copy_of(clone, tmp_path / "copy")
    (copy.files / "an odd 'name'").write_text("\x1b[8mhidden\n")
    (copy.files / "link").symlink_to("fix.patch")
    copy.tree()
    assert run(copy, "full", "an odd 'name'") == "^[[8mhidden\n"
    assert run(copy, "full", "link") == "(a symbolic link to fix.patch)\n"
    assert run(copy, "diff", "fix.patch") == "(no changes)\n"
    # Edited, but not through a symbolic link
    run(copy, "edit", "link")
    assert (copy.files / "fix.patch").read_text() == "a fix\n"
    run(copy, "edit", "fix.patch")
    assert "+a change" in run(copy, "diff", "fix.patch")
