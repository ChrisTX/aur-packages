"""The checks the hooks run on every commit: quoting, pins, readme, maintainers and sync."""

import json
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from pkgkiln import git, keys, pins, tailor, upstream
from pkgkiln import maintainers as maintainer_lines
from pkgkiln.repo import AUR, GITIGNORE, LOCAL, OVERRIDES, Checkout, kind
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.tools import hook_runner, hook_runner_tool, require


def strip_pkgbuild(names: Sequence[str]) -> list[str]:
    """Packages given as their folders, or as their PKGBUILDs, as the hooks pass them."""
    return [name.removesuffix("/PKGBUILD") for name in names]


# The metadata arrays of a PKGBUILD whose quoting CONTRIBUTING.md sets, per architecture as well
METADATA_ARRAYS = re.compile(
    r"^(arch|license|groups|depends|makedepends|checkdepends|optdepends|provides|conflicts|replaces"
    r"|options|backup|noextract|validpgpkeys)(_.+)?$"
)
BARE = re.compile(r"^!?[A-Za-z0-9._+@/=:,-]+$")


def assignments(node: Any) -> Iterator[dict[str, Any]]:
    """The assignments anywhere in shfmt's syntax tree, so package functions count as well."""
    if isinstance(node, dict):
        yield from node.get("Assigns") or []
        for value in node.values():
            yield from assignments(value)
    elif isinstance(node, list):
        for value in node:
            yield from assignments(value)


def quoting_problem(parts: list[dict[str, Any]]) -> str | None:
    """What's wrong with the quoting of an array's element, made of these parts, if anything."""
    if len(parts) > 1:
        if any(part.get("Type") in ("SglQuoted", "DblQuoted") for part in parts):
            return "a word quoted in part, double-quote it as a whole"
        return None
    part = parts[0]
    if part.get("Type") == "SglQuoted":
        value = part.get("Value", "")
        return f"'{value}' is a plain word, write it unquoted" if BARE.match(value) else None
    if part.get("Type") == "DblQuoted":
        inner = part.get("Parts") or []
        if not all(p.get("Type") == "Lit" for p in inner):
            return None
        text = "".join(p.get("Value", "") for p in inner)
        if BARE.match(text):
            return f'"{text}" is a plain word, write it unquoted'
        if "'" in text:
            return None
        return f'"{text}" has nothing that expands, single-quote it'
    return None


def syntax_tree(pkgbuild: Path) -> Any:
    """shfmt's syntax tree of a PKGBUILD."""
    return json.loads(
        subprocess.run(
            ["shfmt", "-ln", "bash", "--to-json"],
            input=pkgbuild.read_text(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )


def quoting_findings(pkgbuild: Path, label: str) -> list[str]:
    """The quoting problems of the metadata arrays of a PKGBUILD, as file:line:column: messages."""
    tree = syntax_tree(pkgbuild)
    findings: list[tuple[int, int, str]] = []
    for assign in assignments(tree):
        name = (assign.get("Name") or {}).get("Value", "")
        array = assign.get("Array")
        if array is None or not METADATA_ARRAYS.match(name):
            continue
        # An empty array (depends=()) has no elements at all
        for element in array.get("Elems") or []:
            parts = (element.get("Value") or {}).get("Parts") or []
            if parts and (problem := quoting_problem(parts)):
                position = element.get("Pos") or {}
                line, column = position.get("Line", 0), position.get("Col", 0)
                findings.append((line, column, f"{label}:{line}:{column}: {name}: {problem}"))
    return [finding for *_, finding in sorted(findings)]


def run_quoting(checkout: Checkout, packages: Sequence[str]) -> int:
    """The quoting of the metadata arrays against CONTRIBUTING.md, from shfmt's syntax tree."""
    require("quoting", [("shfmt", "shfmt")])
    status = 0
    for package in checkout.select(strip_pkgbuild(packages)):
        for finding in quoting_findings(checkout.root / package / "PKGBUILD", f"{package}/PKGBUILD"):
            print(finding, file=sys.stderr)
            status = 1
    return status


# The variables of the environment that makepkg's own steps after the PKGBUILD's functions depend on:
# its signing runs gpg in the keyring of HOME (or GNUPGHOME), strip, debugedit and bsdtar run from
# PATH with the libraries of the system, in TMPDIR. makepkg runs the functions in its own shell, so
# what one of them exports stays for the functions after it and for those steps.
LEAKING = frozenset({"HOME", "GNUPGHOME", "TMPDIR", "PATH", "LD_LIBRARY_PATH", "LD_PRELOAD"})
# The nodes of shfmt's syntax tree whose commands run in a subshell, which keeps its environment
SUBSHELLS = frozenset({"Subshell", "CmdSubst", "ProcSubst"})


def leaks(name: str) -> bool:
    return name in LEAKING or name.startswith("XDG_")


def environment_findings(pkgbuild: Path, label: str) -> list[str]:
    """The variables of LEAKING (and XDG_*) a PKGBUILD sets for makepkg's shell, rather than for a
    function or a command: by export, declare -g (or declare outside a function), or an assignment
    of its own, as they are exported already. local, local -x and VAR=value command are fine, as is
    anything in a subshell. As file:line:column: messages."""
    findings: list[tuple[int, int, str]] = []

    def found(node: dict[str, Any], name: str, how: str) -> None:
        position = node.get("Pos") or {}
        line, column = position.get("Line", 0), position.get("Col", 0)
        findings.append(
            (
                line,
                column,
                (
                    f"{label}:{line}:{column}: {name}: {how} stays set for the functions after it and for "
                    "makepkg's own steps (its signing runs gpg in the keyring of HOME): use local -x, or "
                    "VAR=value for a single command"
                ),
            )
        )

    def walk(node: Any, in_function: bool) -> None:
        if isinstance(node, list):
            for value in node:
                walk(value, in_function)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("Type")
        if kind in SUBSHELLS:
            return
        if kind == "FuncDecl":
            walk(node.get("Body"), True)
            return
        if kind == "DeclClause":
            variant = (node.get("Variant") or {}).get("Value", "")
            arguments = node.get("Args") or []
            flags = "".join(
                part.get("Value", "")
                for argument in arguments
                if argument.get("Naked") and not argument.get("Name")
                for part in (argument.get("Value") or {}).get("Parts") or []
                if part.get("Type") == "Lit" and part.get("Value", "").startswith("-")
            )
            for argument in arguments:
                name = (argument.get("Name") or {}).get("Value", "")
                # A bare export NAME changes nothing for a variable that is exported already
                if not leaks(name) or argument.get("Value") is None:
                    continue
                if variant == "export":
                    found(argument, name, "export")
                elif variant in ("declare", "typeset") and ("g" in flags or not in_function):
                    found(argument, name, f"{variant} {flags}".strip())
        elif kind == "CallExpr" and not node.get("Args"):
            for assign in node.get("Assigns") or []:
                name = (assign.get("Name") or {}).get("Value", "")
                if leaks(name):
                    found(assign, name, "an assignment")
        for key, value in node.items():
            if key not in ("Args", "Assigns") or kind not in ("DeclClause", "CallExpr"):
                walk(value, in_function)

    walk(syntax_tree(pkgbuild), False)
    return [finding for *_, finding in sorted(findings)]


def run_environment(checkout: Checkout, packages: Sequence[str]) -> int:
    """The variables of makepkg's own steps that the PKGBUILDs set for its shell (see LEAKING)."""
    require("environment", [("shfmt", "shfmt")])
    status = 0
    selected = checkout.select(strip_pkgbuild(packages))
    if not packages:
        # Arch Linux's packages in overrides/ keep Arch's style, as with the hook
        selected = [package for package in selected if kind(package) != OVERRIDES]
    for package in selected:
        for finding in environment_findings(checkout.root / package / "PKGBUILD", f"{package}/PKGBUILD"):
            print(finding, file=sys.stderr)
            status = 1
    return status


# A row of README.md's tables of the packages: its link, the AUR's or a folder's
README_ROW = re.compile(
    r"^\| \[([^]]+)\]\((https://aur\.archlinux\.org/(packages|pkgbase)/|([\w.-]+/)?(local|overrides)/)"
)


def readme_row(srcinfo: Srcinfo, folder: str) -> str:
    """The row README.md has for a package in a folder, for local/ and overrides/ its start only.

    The link (the AUR's, or the folder for local/ and overrides/), the packages of a split package,
    its pkgdesc and the AUR version badge; the columns after the description of local/ (why) and
    those of overrides/ are free text.
    """
    base = srcinfo.pkgbase
    if kind(folder) == OVERRIDES:
        return f"| [{base}]({folder}) | "
    if kind(folder) == LOCAL:
        return f"| [{base}]({folder}) | {srcinfo.pkgdesc()} | "
    names = srcinfo.pkgnames()
    first = names[0]
    if names == [base]:
        link = f"[{base}](https://aur.archlinux.org/packages/{base})"
    else:
        listed = ", ".join(f"`{name}`" for name in names)
        link = f"[{base}](https://aur.archlinux.org/pkgbase/{base}) ({listed})"
    badge = (
        f"[![AUR version](https://img.shields.io/aur/version/{first}?label=)]"
        f"(https://aur.archlinux.org/packages/{first})"
    )
    return f"| {link} | {srcinfo.pkgdesc()} | {badge} |"


def run_readme(checkout: Checkout) -> int:
    """README.md's tables against the packages: exactly one row each, and no row of no package."""
    status = 0
    rows: dict[str, str] = {}
    for line in (checkout.root / "README.md").read_text().splitlines():
        if match := README_ROW.match(line):
            if match[1] in rows:
                print(f"README.md: more than one row for {match[1]}")
                status = 1
            rows[match[1]] = line
    seen = set()
    for folder in checkout.package_dirs():
        srcinfo = Srcinfo.load(checkout.root / folder)
        seen.add(srcinfo.pkgbase)
        expected = readme_row(srcinfo, folder)
        row = rows.get(srcinfo.pkgbase)
        if row is None:
            print(f"README.md: no row for {folder}, which should start with:\n  {expected}")
            status = 1
        elif row != expected and (kind(folder) == AUR or not row.startswith(expected)):
            print(f"README.md: the row of {folder} should be (or start with):\n  {expected}\nnot:\n  {row}")
            status = 1
    for base in rows:
        if base not in seen:
            print(f"README.md: a row for {base}, which isn't a package")
            status = 1
    return status


def run_maintainers(checkout: Checkout, packages: Sequence[str], aur: bool, as_json: bool) -> int:
    """The # Maintainer: and # Contributor: lines, or with aur against the AUR's maintainers.

    The packages of overrides/ keep Arch Linux's lines, so they're left out.
    """
    folders = [p for p in checkout.select(strip_pkgbuild(packages)) if kind(p) != OVERRIDES]
    if not folders:
        return 0
    if not aur:
        return maintainer_lines.check(folders, author=False)
    found = maintainer_lines.notes(folders)
    if as_json:
        print(json.dumps(found))
        return 0
    for note in found:
        print(f"{note['folder']}: {note['message']}")
    return 1 if found else 0


# A pkgrel of the AUR: a whole number, the .1 of local/ and overrides/ (above what they replace,
# below its next release) has no reason there
AUR_PKGREL = re.compile(r"^[1-9][0-9]*$")


def pkgrel_problem(srcinfo: Srcinfo) -> str | None:
    """What's wrong with the pkgrel of a package published to the AUR, if anything."""
    pkgrel = srcinfo.first("pkgrel")
    if AUR_PKGREL.match(pkgrel):
        return None
    return (
        f"pkgrel {pkgrel} isn't a whole number: a .1 is for local/ and overrides/, which sit above what "
        "they replace; on the AUR, give it the next whole one"
    )


def run_pkgrel(checkout: Checkout, packages: Sequence[str]) -> int:
    """That the packages published to the AUR (the top level) have a whole pkgrel (the hook)."""
    status = 0
    names = [re.sub(r"/(\.SRCINFO|PKGBUILD)$", "", path) for path in packages]
    for package in checkout.select(list(dict.fromkeys(names))):
        if kind(package) != AUR:
            continue
        if problem := pkgrel_problem(Srcinfo.load(checkout.root / package)):
            print(f"{package}: {problem}", file=sys.stderr)
            status = 1
    return status


def gitignore_missing(text: str) -> list[str]:
    """The patterns of the archlinuxpackages template (GITIGNORE) a .gitignore lacks; its comments
    and where a package adds its own lines don't matter."""
    have = {line.strip() for line in text.splitlines()}
    return [line for line in GITIGNORE.splitlines() if line and not line.startswith("#") and line not in have]


def run_gitignore(checkout: Checkout, packages: Sequence[str]) -> int:
    """Each package's .gitignore against the archlinuxpackages template, which ignores the builds'
    downloads, packages and logs (makechrootpkg moves its logs next to the PKGBUILD)."""
    status = 0
    for package in checkout.select(packages):
        path = checkout.root / package / ".gitignore"
        if not path.is_file():
            print(
                f"{package}/.gitignore is missing: start it from the archlinuxpackages template",
                file=sys.stderr,
            )
            status = 1
        elif missing := gitignore_missing(path.read_text()):
            print(
                f"{package}/.gitignore lacks patterns of the archlinuxpackages template: {' '.join(missing)}",
                file=sys.stderr,
            )
            status = 1
    return status


# The files every package copies from templates/package, so it can be checked on its own
TEMPLATE_FILES = (".editorconfig", ".pre-commit-config.yaml", ".typos.toml")


def run_sync(checkout: Checkout, packages: Sequence[str], dry_run: bool) -> int:
    """Copy templates/package into the packages and write the top level's configuration from it.

    With dry_run, only report the files that differ, and fail then. Arch Linux's packages in
    overrides/ keep their own files, unless an override has copies of its own.
    """
    root = checkout.root
    template = root / "templates" / "package"

    def content(*files: Path) -> str:
        return "".join(file.read_text() for file in files).rstrip("\n") + "\n"

    wanted: list[tuple[Path, str]] = []
    for package in checkout.select(packages):
        if kind(package) == OVERRIDES and not (root / package / ".pre-commit-config.yaml").exists():
            continue
        # Tailored to the package: the hooks and typos entries its files need (tailor.py)
        files = tailor.package_files(root / package, tailor.listed(root / package))
        editorconfig = content(template / ".editorconfig")
        hooks = tailor.hooks(content(template / ".pre-commit-config.yaml"), files)
        # typos checks the package's copies too, which name the tools of its hooks
        typos = tailor.typos(content(template / ".typos.toml"), files, [hooks, editorconfig])
        wanted += [
            (root / package / ".editorconfig", editorconfig),
            (root / package / ".pre-commit-config.yaml", hooks),
            (root / package / ".typos.toml", typos),
        ]
    wanted += [
        (root / ".editorconfig", content(template / ".editorconfig")),
        (root / ".typos.toml", content(template / ".typos.toml")),
        (
            root / ".pre-commit-config.yaml",
            # The overrides keep Arch Linux's style: the template's ^overrides/ is where they are in the
            # layout in use (packages/overrides/), which inside a package matches nothing
            content(template / ".pre-commit-config.yaml", root / "templates" / "root-hooks.yaml").replace(
                "^overrides/", "^" + checkout.folder_for(OVERRIDES, "")
            ),
        ),
    ]
    status = 0
    for path, text in wanted:
        if path.exists() and path.read_text() == text:
            continue
        name = path.relative_to(root)
        if dry_run:
            print(f"Differs from the template: {name}", file=sys.stderr)
            status = 1
        else:
            path.write_text(text)
            print(f"Updated {name}")
    return status


def run_package_hooks(packages: Sequence[str], stage: list[str]) -> int:
    """The hooks of the packages' own .pre-commit-config.yaml on their files."""
    runner = hook_runner()
    if runner == "prek":
        # prek's workspace has a project per package folder, named package/
        files = git_files(packages)
        return subprocess.run(
            ["prek", "run", "--refresh", *stage, *(f"{p}/" for p in packages), "--files", *files], check=False
        ).returncode
    # pre-commit has no workspaces: one package after the other, with its configuration
    status = 0
    for package in packages:
        command = ["pre-commit", "run", *stage, "--config", f"{package}/.pre-commit-config.yaml"]
        status |= subprocess.run([*command, "--files", *git_files([package])], check=False).returncode
    return status


def git_files(packages: Sequence[str]) -> list[str]:
    """The files of packages, tracked or new, without the ignored ones (downloads, builds): a new
    package's files are checked before they're added."""
    return git.paths("ls-files", "--cached", "--others", "--exclude-standard", "--", *packages)


def run_check(checkout: Checkout, packages: Sequence[str], manual: bool) -> int:
    """The checks of .pre-commit-config.yaml, with manual also those that only run on request.

    Packages given, only theirs: the hooks of their own .pre-commit-config.yaml, and those of the
    top level that check single packages (templates, gitignore, quoting, environment, pins, pkgrel, upstream,
    maintainers), not for
    overrides/ where the hooks leave them out either. The top level's copies of the package hooks would check
    the same files again, and its other hooks check every package.
    """
    require("check", [hook_runner_tool()])
    runner = hook_runner()
    if not packages:
        refresh = ["--refresh"] if runner == "prek" else []
        status = subprocess.run([runner, "run", *refresh, "--all-files"], check=False).returncode
        if manual:
            stage = ["--hook-stage", "manual"]
            status |= subprocess.run([runner, "run", *refresh, *stage, "--all-files"], check=False).returncode
        return 1 if status else 0
    selected = checkout.select(packages)
    # Arch Linux's packages in overrides/ have no configuration of their own, unless an override got one
    configured = [p for p in selected if (checkout.root / p / ".pre-commit-config.yaml").exists()]
    status = run_package_hooks(configured, []) if configured else 0
    if manual and configured:
        status |= run_package_hooks(configured, ["--hook-stage", "manual"])
    status |= run_sync(checkout, selected, dry_run=True)
    status |= keys.run_keys(checkout, selected, fetch=False)
    status |= run_gitignore(checkout, selected)
    ours = [p for p in selected if kind(p) != OVERRIDES]
    if ours:
        status |= run_quoting(checkout, ours)
        status |= run_environment(checkout, ours)
        status |= pins.run_pins(checkout, ours)
        status |= run_pkgrel(checkout, ours)
        status |= upstream.run_check(checkout, ours)
        status |= run_maintainers(checkout, ours, aur=False, as_json=False)
    return 1 if status else 0
