"""The launcher of pkgkiln and pkgkiln-dev: the checkout to work on, and whose code runs.

An installed pkgkiln runs its own code, with the checkout as data: its version is the package's,
however old the checkout is. pkgkiln-dev maintains a checkout, whose git hooks and configuration go
with its code, so the installed one hands over to the checkout's own ./pkgkiln-dev, and so do both
programs as symlinks to a checkout's script. Which of the two it is goes along in $PKGKILN_TOOL, as a
script started by its shebang only sees its own path.
"""

import os
import pwd
import subprocess
import sys
from pathlib import Path

USER = "pkgkiln"
DEV = "pkgkiln-dev"
# The build user (system.BUILD_USER), named here as the launcher imports nothing of the package
BUILD_USER = "pkgkiln"
# The folder of the code that runs
CODE = Path(__file__).resolve().parent


def is_checkout(path: Path) -> bool:
    """A checkout of a registry: a folder with the checkout's script and the package template."""
    return (path / DEV).is_file() and (path / "templates" / "package").is_dir()


def runs_installed_code_only() -> bool:
    """As root and as the build user, only the installed package's code runs, never a checkout's,
    which its user could change (docs/design/library.md, Who owns what)."""
    try:
        return os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name == BUILD_USER
    except KeyError:
        return False


def installed(folder: Path) -> bool:
    """A root-owned folder in /usr nobody else can write to: the installed package's code."""
    info = folder.stat()
    return info.st_uid == 0 and not info.st_mode & 0o022 and str(folder.resolve()).startswith("/usr/")


def runs_own_code(tool: str) -> bool:
    """Whether this code does the work itself, whatever the checkout: as root and as the build user,
    and as pkgkiln if it's installed rather than a checkout's."""
    return runs_installed_code_only() or (tool == USER and not is_checkout(CODE.parent))


def find_checkout(program: str, tool: str) -> Path | None:
    """The checkout to work on, None if it has to run that checkout's own script instead.

    Run from a checkout (./pkgkiln-dev, or its path), that one. Run from elsewhere, e.g. installed
    or a symlink on PATH, the checkout of the current directory, else $PKGKILN_HOME, else the one
    the symlink points into; then that checkout's own script runs, unless this code is to do it.
    """
    script = Path(program).resolve()
    if is_checkout(Path(program).parent):
        return script.parent
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    home = os.environ.get("PKGKILN_HOME", "")
    if top and is_checkout(Path(top)):
        root = Path(top)
    elif home:
        if not is_checkout(Path(home)):
            sys.exit(f"{tool}: PKGKILN_HOME isn't a checkout of a registry: {home}")
        root = Path(home)
    elif is_checkout(script.parent):
        root = script.parent
    else:
        sys.exit(f"{tool}: not in a checkout of a registry, set PKGKILN_HOME to one")
    if runs_own_code(tool):
        # The checkout's files as data, read by this installed code, never its code run
        return root.resolve()
    # Relative paths in the arguments (--repo, commit-msg's file) are relative to where it was called
    os.environ["PKGKILN_CWD"] = os.getcwd()
    os.environ["PKGKILN_TOOL"] = tool
    os.execv(root.resolve() / DEV, [DEV, *sys.argv[1:]])
    return None


def tool_of(program: str) -> str:
    """Which program runs: the one the launcher passed on, else by its name (python -m pkgkiln is
    pkgkiln)."""
    passed = os.environ.pop("PKGKILN_TOOL", "")
    if passed in (USER, DEV):
        return passed
    return DEV if Path(program).name == DEV else USER


def main() -> int:
    """Run pkgkiln or pkgkiln-dev, by the program's name, on its checkout."""
    tool = tool_of(sys.argv[0])
    if runs_installed_code_only() and not installed(CODE):
        sys.exit(
            f"{tool}: as root or as the build user only the installed package runs, not a checkout's code"
        )
    if runs_installed_code_only():
        # What root and the build user write is for others to read (a repository, the builds staged for
        # it), whatever umask sudo kept of the person's
        os.umask(0o022)
    if os.geteuid() == 0:
        # As root only the commit of a staged change and the check of pacman's hook, from this
        # installed code: never a checkout's, which its user could change (docs/design/library.md,
        # Who owns what)
        if sys.argv[1:] == ["rebuild-check"]:
            from pkgkiln.rebuild import run_check

            return run_check()
        if sys.argv[1:3] != ["repo", "commit"] or len(sys.argv) != 4:
            sys.exit(f"{tool}: doesn't run as root, apart from repo commit through sudo and rebuild-check")
        from pkgkiln.commit import run_commit

        return run_commit(Path(sys.argv[3]))
    if tool == USER and sys.argv[1:2] == ["dev"]:
        # pkgkiln-dev's commands, with the checkout's code as well
        tool = DEV
        del sys.argv[1]
    root = find_checkout(sys.argv[0], tool)
    if root is None:
        return 1
    cwd = Path(os.environ.pop("PKGKILN_CWD", os.getcwd()))
    os.chdir(root)
    if not runs_own_code(tool):
        # The checkout's own code first
        sys.path.insert(0, str(root))
    from pkgkiln.cli import run

    try:
        return run(root, cwd, sys.argv[1:], tool)
    except KeyboardInterrupt:
        # The person's own process says it, not the build user's within it
        if not runs_installed_code_only():
            print(f"\n{tool}: stopped", file=sys.stderr)
        return 130


def main_dev() -> int:
    """pkgkiln-dev's entry point: pkgkiln-dev whatever the installed script is called."""
    os.environ.setdefault("PKGKILN_TOOL", DEV)
    return main()
