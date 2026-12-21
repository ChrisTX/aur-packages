"""The man pages made from the command table."""

import shutil
import subprocess
from pathlib import Path

import pytest

from pkgkiln import cli, manpage
from pkgkiln.repo import Checkout


def test_escape() -> None:
    # options stay ASCII minus signs, a leading dot isn't a request, backslashes print
    assert manpage.escape("--add") == "\\-\\-add"
    assert manpage.escape(".SRCINFO\n'quoted") == "\\&.SRCINFO\n\\&'quoted"
    assert manpage.escape("a\\b") == "a\\eb"
    assert manpage.escape("…") == "\\[u2026]"


def test_pages() -> None:
    pages = manpage.pages()
    expected = []
    for tool in (cli.USER, cli.DEV):
        names = [n for n, c in cli.TABLE.commands.items() if not c.hidden and n in cli.commands_of(tool)]
        expected += [f"{tool}.1", *(f"{tool}-{name}.1" for name in names)]
    assert sorted(pages) == sorted(expected)
    build = pages["pkgkiln-build.1"]
    assert build.startswith(".TH PKGKILN\\-BUILD 1 ")
    assert ".SH NAME\npkgkiln\\-build \\- Build packages and their dependencies" in build
    assert ".SH SYNOPSIS\n.B pkgkiln\\-dev push\n" in pages["pkgkiln-dev-push.1"]
    # the paragraphs of the help, the options with their values
    assert build.count("\n.PP\n") == cli.TABLE.commands["build"].help.count("\n\n")
    assert ".TP\n\\fB\\-\\-target\\fR \\fITARGET\\fR\n" in build
    assert ".SH COMMANDS\n.TP\n\\fBcheck\\fR [PACKAGE...]\n" in pages["pkgkiln-dev-overrides.1"]
    # the overview refers to every command's page
    for tool in (cli.USER, cli.DEV):
        for name in cli.commands_of(tool):
            page = f"{tool}-{name}".replace("-", "\\-")
            assert f".BR {page} (1)\n" in pages[f"{tool}.1"]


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
    (folder / "pkgkiln-gone.1").write_text("a command that is gone\n")
    # aur-packages, pkgkiln's name before
    (folder / "aur-packages-build.1").write_text("an old page\n")
    (folder / "other.1").write_text("someone else's page\n")
    assert manpage.run_install(folder) == 0
    names = {path.name for path in folder.iterdir()}
    assert names == {*manpage.pages(), "other.1"}
    assert (folder / "pkgkiln-build.1").read_text() == manpage.pages()["pkgkiln-build.1"]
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
    assert shown[-1] == manpage.pages()["pkgkiln-build.1"]
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man", "push"], cli.DEV) == 0
    assert shown[-1] == manpage.pages()["pkgkiln-dev-push.1"]
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man"]) == 0
    assert shown[-1] == manpage.overview_page()
    assert cli.run(checkout.root, checkout.cwd, ["help", "--man", "nope"]) == 2
    assert "unknown command: nope" in capsys.readouterr().err


def test_page_without_terminal(capsys: pytest.CaptureFixture[str]) -> None:
    # not a terminal: the help is written as it is, without a pager
    cli.page("text\n")
    assert capsys.readouterr().out == "text\n"
