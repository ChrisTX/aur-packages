"""The man pages made from the command table."""

import shutil
import subprocess
from pathlib import Path

import pytest

from aur_packages import cli, manpage
from aur_packages.repo import Checkout


def test_escape() -> None:
    # options stay ASCII minus signs, a leading dot isn't a request, backslashes print
    assert manpage.escape("--add") == "\\-\\-add"
    assert manpage.escape(".SRCINFO\n'quoted") == "\\&.SRCINFO\n\\&'quoted"
    assert manpage.escape("a\\b") == "a\\eb"
    assert manpage.escape("…") == "\\[u2026]"


def test_pages() -> None:
    pages = manpage.pages()
    visible = [name for name, command in cli.TABLE.commands.items() if not command.hidden]
    assert sorted(pages) == sorted(["aur-packages.1", *(f"aur-packages-{name}.1" for name in visible)])
    build = pages["aur-packages-build.1"]
    assert build.startswith(".TH AUR\\-PACKAGES\\-BUILD 1 ")
    assert ".SH NAME\naur\\-packages\\-build \\- Build packages and their dependencies" in build
    # the paragraphs of the help, the options with their values
    assert build.count("\n.PP\n") == cli.TABLE.commands["build"].help.count("\n\n")
    assert ".TP\n\\fB\\-\\-target\\fR \\fITARGET\\fR\n" in build
    assert ".SH COMMANDS\n.TP\n\\fBcheck\\fR [PACKAGE...]\n" in pages["aur-packages-overrides.1"]
    # the overview refers to every command's page
    for name in visible:
        assert f".BR aur\\-packages\\-{name.replace('-', '\\-')} (1)\n" in pages["aur-packages.1"]


@pytest.mark.skipif(shutil.which("groff") is None, reason="groff isn't installed")
def test_pages_render_cleanly() -> None:
    for name, page in manpage.pages().items():
        result = subprocess.run(
            ["groff", "-man", "-ww", "-z", "-rLL=100n"],
            input=page,
            text=True,
            capture_output=True,
            check=True,
        )
        assert not result.stderr, (name, result.stderr)


def test_install_and_remove(tmp_path: Path) -> None:
    folder = tmp_path / "man1"
    folder.mkdir()
    (folder / "aur-packages-gone.1").write_text("a command that is gone\n")
    (folder / "other.1").write_text("someone else's page\n")
    assert manpage.run_install(folder) == 0
    names = {path.name for path in folder.iterdir()}
    assert names == {*manpage.pages(), "other.1"}
    assert (folder / "aur-packages-build.1").read_text() == manpage.pages()["aur-packages-build.1"]
    assert manpage.run_remove(folder) == 0
    assert {path.name for path in folder.iterdir()} == {"other.1"}


def test_install_into_a_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # install --dir, for a package: the pages, without man-db's index, which is the system's
    monkeypatch.setattr(manpage, "update_index", lambda folder: pytest.fail("indexed"))
    folder = tmp_path / "pkg" / "usr" / "share" / "man" / "man1"
    assert manpage.run_install(folder) == 0
    assert {path.name for path in folder.iterdir()} == set(manpage.pages())


def test_help_man(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shown: list[str] = []

    def show(page: str) -> int:
        shown.append(page)
        return 0

    monkeypatch.setattr(manpage, "show", show)
    checkout = Checkout(tmp_path, tmp_path)
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man", "build"]) == 0
    assert shown[-1] == manpage.pages()["aur-packages-build.1"]
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man"]) == 0
    assert shown[-1] == manpage.overview_page()
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man", "nope"]) == 2
    assert "unknown command: nope" in capsys.readouterr().err


def test_page_without_terminal(capsys: pytest.CaptureFixture[str]) -> None:
    # not a terminal: the help is written as it is, without a pager
    cli.page("text\n")
    assert capsys.readouterr().out == "text\n"
