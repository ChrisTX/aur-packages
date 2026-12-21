"""Man pages generated from the command table: pkgkiln(1) and pkgkiln-dev(1), and one page per command.

The pages are made from the same texts as the help, so the two never drift apart: the overview of
each program's help becomes pkgkiln(1) or pkgkiln-dev(1), each command's page pkgkiln-COMMAND(1) or
pkgkiln-dev-COMMAND(1). They aren't kept in
the repository; help --man shows one, man install writes them where man finds them.
"""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from pkgkiln import cli

# The variables of the environment the commands read, for pkgkiln(1) and pkgkiln-dev(1)
ENVIRONMENT = (
    ("PKGKILN_HOME", "the checkout to work on when run from outside one, see DESCRIPTION"),
    ("AUR_BUILD_CHROOT", "the folder of the chroots of build and sync (/var/lib/pkgkiln-chroot)"),
    ("AUR_PACMAN_AUTH", "what runs commands as root instead of sudo, as for aurutils"),
    ("GPGKEY", "the key build --add and sync sign with, else gpg's default key"),
    ("PAGER", "the pager of the help on a terminal (less, with LESS=FRX unless LESS is set)"),
)


def escape(text: str) -> str:
    """Text for roff: backslashes and hyphens escaped (options stay copyable as ASCII minus signs),
    characters beyond ASCII by their code point, and no line starting with a control character."""
    text = text.replace("\\", "\\e").replace("-", "\\-")
    # Characters beyond ASCII by their code point, as groff reads its input as Latin-1 without preconv
    text = "".join(c if ord(c) < 128 else f"\\[u{ord(c):04X}]" for c in text)
    return re.sub(r"^([.'])", r"\\&\1", text, flags=re.MULTILINE)


def paragraphs(text: str) -> str:
    """The paragraphs of a help text, each a roff paragraph."""
    return "\n.PP\n".join(escape(paragraph) for paragraph in text.split("\n\n"))


# What each program's page says it does
PURPOSES = {
    cli.USER: "build packages from registries of PKGBUILDs into the aurutils repository",
    cli.DEV: "build, check and publish the packages of a registry",
}


@contextmanager
def as_tool(tool: str) -> Iterator[None]:
    """The texts of the help as the program has them, for its pages."""
    before, cli.TOOL = cli.TOOL, tool
    try:
        yield
    finally:
        cli.TOOL = before


def page_name(command: cli.Command | None) -> str:
    return cli.TOOL if command is None else f"{cli.TOOL}-{command.name}"


def header(name: str) -> str:
    title = escape(name.upper())
    # Neither hyphenated nor justified, so that options, paths and package names stay whole: groff's
    # man macros reset both at each paragraph from AD and HY (groff_man(7)), other formatters take
    # .ad l and .nh
    return f'.TH {title} 1 "" "pkgkiln" "pkgkiln manual"\n.ds AD l\n.nr HY 0\n.ad l\n.nh\n'


def command_page(command: cli.Command) -> str:
    """The page of a command: NAME, SYNOPSIS, DESCRIPTION, its subcommands and its options."""
    name = page_name(command)
    text = header(name)
    text += f".SH NAME\n{escape(name)} \\- {escape(command.summary())}\n"
    text += f".SH SYNOPSIS\n.B {escape(cli.TOOL)} {escape(command.name)}\n{escape(cli.synopsis(command))}\n"
    text += f".SH DESCRIPTION\n{paragraphs(command.help)}\n"
    if command.subcommands:
        text += ".SH COMMANDS\n"
        for sub in command.subcommands:
            sub_synopsis = cli.synopsis(sub)
            head = f"\\fB{escape(sub.name)}\\fR" + (f" {escape(sub_synopsis)}" if sub_synopsis else "")
            text += f".TP\n{head}\n{paragraphs(sub.help)}\n"
    if command.options:
        text += ".SH OPTIONS\n"
        for option in command.options:
            names = ", ".join(f"\\fB{escape(name)}\\fR" for name in option.names)
            value = f" \\fI{escape(option.value)}\\fR" if option.value else ""
            text += f".TP\n{names}{value}\n{escape(option.help)}\n"
    text += f".SH SEE ALSO\n.BR {escape(cli.TOOL)} (1)\n"
    return text


def overview_page() -> str:
    """pkgkiln(1) or pkgkiln-dev(1): the introduction of the help, the commands by group with their
    pages, and the environment."""
    tool = escape(cli.TOOL)
    text = header(cli.TOOL)
    text += f".SH NAME\n{tool} \\- {escape(PURPOSES[cli.TOOL])}\n"
    text += f".SH SYNOPSIS\n.B {tool}\nCOMMAND [OPTION...] [PACKAGE...]\n"
    intro = "\n".join(
        line for line in cli.INTROS[cli.TOOL].split("\n") if not line.startswith("Usage:")
    ).strip()
    text += f".SH DESCRIPTION\n{paragraphs(intro)}\n"
    text += ".SH COMMANDS\n"
    for title, names in cli.GROUPS[cli.TOOL]:
        text += f".SS {escape(title)}\n"
        for name in names:
            command = cli.TABLE.commands[name]
            text += f".TP\n.BR {escape(page_name(command))} (1)\n{escape(command.summary())}\n"
    text += ".SH ENVIRONMENT\n"
    for variable, meaning in ENVIRONMENT:
        text += f".TP\n.B {escape(variable)}\n{escape(meaning)}\n"
    text += (
        ".SH SEE ALSO\n"
        "CONTRIBUTING.md of the checkout, for the conventions of the packages and how the commands fit "
        f"together;\n.BR {escape(cli.DEV if cli.TOOL == cli.USER else cli.USER)} (1),\n.BR makepkg (8),\n"
        ".BR pkgctl (1)\n"
    )
    return text


def pages() -> dict[str, str]:
    """Every page of both programs, by its file name."""
    result = {}
    for tool in (cli.USER, cli.DEV):
        with as_tool(tool):
            result[f"{tool}.1"] = overview_page()
            names = cli.commands_of(tool)
            for command in cli.TABLE.commands.values():
                if command.name in names and not command.hidden:
                    result[f"{page_name(command)}.1"] = command_page(command)
    return result


def page_of(name: str | None) -> str | None:
    """The page of a command of the program run by its name, or the program's own page without
    one; None for no command."""
    if name is None:
        return overview_page()
    command = cli.TABLE.get(name) if name in cli.commands_of(cli.TOOL) else None
    return command_page(command) if command is not None and not command.hidden else None


def show(page: str) -> int:
    """Show a page with man, as a local file read from standard input."""
    man = shutil.which("man")
    if man is None:
        print(f"{cli.TOOL}: man isn't installed (man-db)", file=sys.stderr)
        return 1
    return subprocess.run([man, "-l", "-"], input=page, text=True, check=False).returncode


def man_dir() -> Path:
    """Where man finds a user's pages: man1 of $XDG_DATA_HOME/man, for a PATH with ~/.local/bin."""
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "man" / "man1"


def installed(folder: Path) -> list[Path]:
    """The pages of pkgkiln in a folder, also those of commands that are gone, and those of
    aur-packages, its name before."""
    return sorted(
        page
        for name in ("pkgkiln", "aur-packages")
        for page in (*folder.glob(f"{name}.1"), *folder.glob(f"{name}-*.1"))
    )


def update_index(folder: Path) -> None:
    """Update man-db's index of the folder for apropos and whatis, if mandb is there."""
    mandb = shutil.which("mandb")
    if mandb is not None:
        subprocess.run([mandb, "--quiet", "--user-db", str(folder.parent)], check=False)


def run_install(folder: Path | None = None) -> int:
    """Write the pages, replacing those of an earlier install and removing those of commands that
    are gone. Into a folder given (install --dir, for a package) without man-db's index, which
    belongs to the system's man-db then."""
    index = folder is None
    folder = folder or man_dir()
    folder.mkdir(parents=True, exist_ok=True)
    wanted = pages()
    for stale in installed(folder):
        if stale.name not in wanted:
            stale.unlink()
    for name, page in wanted.items():
        (folder / name).write_text(page)
    if not index:
        print(f"Wrote {len(wanted)} man pages to {folder}", file=sys.stderr)
        return 0
    update_index(folder)
    print(
        f"Installed {len(wanted)} man pages in {folder}: man pkgkiln, man pkgkiln-sync, man pkgkiln-dev, … "
        "Run this again after pulling a new version of the checkout.",
        file=sys.stderr,
    )
    return 0


def run_remove(folder: Path | None = None) -> int:
    """Remove the pages again."""
    folder = folder or man_dir()
    removed = installed(folder)
    for page in removed:
        page.unlink()
    if removed:
        update_index(folder)
    print(f"Removed {len(removed)} man pages from {folder}", file=sys.stderr)
    return 0


def run_help(args: Sequence[str]) -> int:
    """help --man [COMMAND]: a page with man."""
    names = [arg for arg in args if arg != "--man"]
    page = page_of(names[0] if names else None)
    if page is None:
        print(f"{cli.TOOL} help: unknown command: {names[0]}", file=sys.stderr)
        return 2
    return show(page)
