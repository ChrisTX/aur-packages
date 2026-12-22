"""The view of a review: the package's files on the left, the one selected on the right, highlighted.

fzf lists the files, bat shows one in full and delta its changes; Enter opens one in $VISUAL or
$EDITOR. Without fzf it's a pager with all of it, without bat or delta the view is plain. The text
goes through reveal.py before the highlighting, so nothing in a file can hide itself.
"""

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from pkgkiln import reveal
from pkgkiln.workcopy import WorkCopy

# Below the list, which is a quarter of the width next to the preview: a key a line there
KEYS = ("↑/↓ file", "space/b scroll", "d changes", "f full", "enter edit", "q to the question")
EDITORS = ("nvim", "vim", "vi", "nano")


def pager(text: str) -> None:
    """Show text in $PAGER (less) on a terminal, else print it. The text has no colours of its own."""
    if not sys.stdout.isatty():
        print(text)
        return
    subprocess.run(os.environ.get("PAGER") or "less", shell=True, input=text, text=True, check=False)


def editor() -> str:
    """The person's editor, a command that can have arguments; the first of the usual ones where the
    environment names none, as over ssh with a command."""
    named = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    return named or next((name for name in EDITORS if shutil.which(name)), "vi")


def delta() -> str:
    # Highlighted as bash where the name says nothing, e.g. *.install; long lines never cut off
    return "delta --default-language=bash --max-line-length=0"


def scripts(copy: WorkCopy) -> dict[str, str]:
    """The commands of the view, each for the file in $1: its content, its changes, editing it."""
    filtered = shlex.join([sys.executable, "-I", "-S", str(Path(reveal.__file__).resolve())])
    full = (
        "bat --color=always --decorations=always --style=numbers --paging=never --wrap=never "
        "--map-syntax='*.install:Bourne Again Shell (bash)' --map-syntax='.SRCINFO:INI' "
        '--file-name="$1"'
        if shutil.which("bat")
        else "cat"
    )
    diff = f'{delta()} --paging=never --width="$FZF_PREVIEW_COLUMNS"' if shutil.which("delta") else "cat"
    since = copy.base or copy.head
    # delta reads the person's configuration, only git here doesn't
    git = shlex.join(
        [
            "env",
            "GIT_CONFIG_GLOBAL=/dev/null",
            "GIT_CONFIG_SYSTEM=/dev/null",
            *copy.command("diff", "--no-color", "--no-ext-diff", "--no-renames", since, "--"),
        ]
    )
    return {
        "full": f"""
if [ -L "$1" ]; then
  printf '(a symbolic link to %s)\\n' "$(readlink -- "$1")" | {filtered}
elif [ -f "$1" ]; then
  {filtered} < "./$1" | {full}
else
  echo '(deleted)'
fi
""",
        "diff": f"""
changes=$({git} "$1" | {filtered})
if [ -n "$changes" ]; then
  printf '%s\\n' "$changes" | {diff}
else
  echo '(no changes)'
fi
""",
        # Not through a symbolic link, which can lead anywhere
        "edit": f"""
if [ -f "$1" ] && ! [ -L "$1" ]; then
  exec {editor()} "./$1"
fi
""",
    }


def keys(beside: bool) -> str:
    """The keys, for the list beside the preview or, on a narrow terminal, above it."""
    return "\n".join(KEYS if beside else (" · ".join(KEYS[:3]), " · ".join(KEYS[3:])))


def browse(copy: WorkCopy, title: str, everything: bool) -> None:
    """Go through the files of a package, all of them or the changed ones, and edit them. The title's
    first line is the frame's, where fzf cuts off what doesn't fit; a second one is above the file,
    where it wraps."""
    if not (sys.stdout.isatty() and shutil.which("fzf")):
        pager(copy.text(everything))
        return
    title, _, subtitle = title.partition("\n")
    paths = {}
    # At the width where the preview gets narrower than --preview-window's limit
    footer = (
        f'if [ "$FZF_COLUMNS" -ge 94 ]; then printf %s {shlex.quote(keys(True))}; '
        f"else printf %s {shlex.quote(keys(False))}; fi\n"
    )
    for name, script in {**scripts(copy), "keys": footer}.items():
        if subtitle and name in ("full", "diff"):
            # The first line stays empty for fzf's line counter, which covers its end
            script = f"printf '\\n%s\\n\\n' {shlex.quote(subtitle)}\n{script}"
        paths[name] = copy.folder / f"{name}.sh"
        paths[name].write_text(script)
    commands = {name: f"sh {shlex.quote(str(path))} {{}}" for name, path in paths.items()}
    names = copy.names(everything)
    subprocess.run(
        fzf(commands, title, "diff" if copy.base and not everything else "full", 3 if subtitle else 0),
        cwd=copy.files,
        input=b"\0".join(os.fsencode(name) for name in names),
        # What is selected at the end means nothing
        stdout=subprocess.DEVNULL,
        check=False,
    )


def fzf(commands: dict[str, str], title: str, first: str, header: int = 0) -> Sequence[str]:
    # The preview's first lines, which stay when it scrolls
    fixed = f",~{header}" if header else ""
    binds = {
        "j": "down",
        "k": "up",
        "space": "preview-page-down",
        "b": "preview-page-up",
        "ctrl-d": "preview-half-page-down",
        "ctrl-u": "preview-half-page-up",
        "g": "preview-top",
        "G": "preview-bottom",
        "q": "abort",
        "f": f"change-preview:{commands['full']}",
        "d": f"change-preview:{commands['diff']}",
    }
    options = [option for key, action in binds.items() for option in ("--bind", f"{key}:{action}")]
    for key in ("enter", "e"):
        options += ["--bind", f"{key}:execute({commands['edit']})+refresh-preview"]
    return [
        "fzf",
        "--read0",
        "--no-input",
        "--no-multi",
        "--no-sort",
        "--layout=reverse",
        "--height=100%",
        "--with-shell=sh -c",
        f"--border-label= {title} ",
        "--border=rounded",
        f"--footer={keys(True)}",
        f"--bind=start,resize:transform-footer({commands['keys']})",
        f"--preview={commands[first]}",
        # Wrapped: what follows many spaces on a line must not be out of sight
        f"--preview-window=right,75%,wrap,border-left{fixed},<70(down,70%,wrap,border-top{fixed})",
        *options,
    ]


def show_diff(text: str) -> None:
    """Show a diff in the pager, highlighted if delta is there."""
    if sys.stdout.isatty() and shutil.which("delta"):
        subprocess.run([*shlex.split(delta()), "--paging=always"], input=text, text=True, check=False)
    else:
        pager(text)
