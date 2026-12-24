"""The packages of local/: ours, not published to the AUR, often reworks of the AUR's packages."""

import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pkgkiln import approvals, aurweb, checks, lookup, maintainers, review
from pkgkiln.git import clean_ignored, git, ok, sign
from pkgkiln.git import run as run_git
from pkgkiln.overrides import (
    add_readme_row,
    arch_version,
    raise_pkgrel,
    regenerate_srcinfo,
    vercmp,
    write_gitignore,
)
from pkgkiln.registries import AurRegistry
from pkgkiln.repo import LOCAL, Checkout, SelectionError, kind, package_name
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.tools import require
from pkgkiln.workcopy import patch_bytes

LICENCE = """\
Copyright Arch Linux Contributors

Permission to use, copy, modify, and/or distribute this software for
any purpose with or without fee is hereby granted.

THE SOFTWARE IS PROVIDED “AS IS” AND THE AUTHOR DISCLAIMS ALL
WARRANTIES WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE
FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY
DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN
AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT
OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""
REUSE = """\
version = 1

[[annotations]]
path = [
  "PKGBUILD",
  "README.md",
  "keys/**",
  ".SRCINFO",
  ".gitignore",
  ".nvchecker.toml",
  "*.install",
  "*.sysusers",
  "*sysusers.conf",
  "*.tmpfiles",
  "*tmpfiles.conf",
  "*.logrotate",
  "*.pam",
  "*.service",
  "*.socket",
  "*.timer",
  "*.desktop",
  "*.hook",
  ".editorconfig",
  ".pre-commit-config.yaml",
  ".typos.toml",
]
SPDX-FileCopyrightText = "Arch Linux contributors"
SPDX-License-Identifier = "0BSD"
"""
SHELLCHECK = "# shellcheck disable=SC2034,SC2154\n# shellcheck shell=bash\n"


def aur_versions(checkout: Checkout, folders: Sequence[str]) -> dict[str, str]:
    """The AUR's versions of the packages of local/, by pkgbase, of those the AUR has."""
    srcinfos = [Srcinfo.load(checkout.root / folder) for folder in folders]
    found: dict[str, dict[str, Any]] = (
        maintainers.aur_info([srcinfo.pkgnames()[0] for srcinfo in srcinfos]) if srcinfos else {}
    )
    return {base: str(package["Version"]) for base, package in found.items()}


def local_status(checkout: Checkout, folder: str, theirs: str | None) -> int:
    """Print how a package of local/ compares with the AUR's package (theirs, its version).

    0 while it's needed, 1 once the AUR has caught up, 2 if the AUR doesn't have the package.
    """
    srcinfo = Srcinfo.load(checkout.root / folder)
    name, ours = srcinfo.pkgbase, srcinfo.version()
    if theirs is None:
        print(f"{name:<30} {ours}, not on the AUR")
        return 2
    if vercmp(theirs, ours) >= 0:
        print(f"{name:<30} {ours}, the AUR has {theirs}: the package of local/ can go")
        return 1
    print(f"{name:<30} {ours}, the AUR has {theirs}")
    return 0


def local_of(checkout: Checkout, packages: Sequence[str]) -> list[str]:
    selected = checkout.select(packages)
    for folder in selected:
        if kind(folder) != LOCAL:
            raise SelectionError(f"Not a package of local/: {folder}")
    return selected


def run_check(checkout: Checkout, packages: Sequence[str]) -> int:
    """Compare the packages of local/ with the AUR, failing if the AUR has caught up with one."""
    folders = (
        local_of(checkout, packages) if packages else [f for f in checkout.package_dirs() if kind(f) == LOCAL]
    )
    theirs = aur_versions(checkout, folders)
    statuses = [
        local_status(checkout, f, theirs.get(Srcinfo.load(checkout.root / f).pkgbase)) for f in folders
    ]
    return 1 if 1 in statuses else 0


def run_remove(checkout: Checkout, packages: Sequence[str], force: bool, dry_run: bool) -> int:
    """Remove packages of local/ once the AUR has caught up with them (or with force), with their rows."""
    if not packages:
        print("Usage: pkgkiln-dev local remove [--force] PACKAGE...", file=sys.stderr)
        return 2
    readme = checkout.root / "README.md"
    folders = local_of(checkout, packages)
    versions = aur_versions(checkout, folders)
    for folder in folders:
        base = package_name(folder)
        theirs = versions.get(Srcinfo.load(checkout.root / folder).pkgbase)
        if local_status(checkout, folder, theirs) != 1 and not force:
            print(
                f"{base}: the AUR hasn't caught up with the package of local/ yet, --force removes it anyway",
                file=sys.stderr,
            )
            return 1
        if dry_run:
            print(f"Would remove {folder} and its README.md row")
            continue
        left = clean_ignored(folder)
        if left:
            print(
                f"{base}: untracked files in {folder} that its .gitignore doesn't ignore, "
                f"which may be your own; move or remove them first: {', '.join(left)}",
                file=sys.stderr,
            )
            return 1
        git("rm", "-r", "-q", "--", folder)
        lines = readme.read_text().splitlines()
        readme.write_text(
            "\n".join(line for line in lines if not line.startswith(f"| [{base}]({folder}) |")) + "\n"
        )
        git("add", "README.md")
        summary = f"local: drop {base}" + (f", the AUR has {theirs}" if theirs else "")
        if run_git("commit", "-q", "-m", summary):
            return 1
        print(f"Removed {folder}")
    return 0


def add_licence(package: Path) -> bool:
    """The licence of the packaging files, as every package has it, unless the AUR's package has one
    of its own; whether it was added."""
    if (package / "LICENSE").exists() or (package / "LICENSES").exists() or (package / "REUSE.toml").exists():
        return False
    (package / "LICENSE").write_text(LICENCE)
    (package / "LICENSES").mkdir()
    (package / "LICENSES" / "0BSD.txt").symlink_to("../LICENSE")
    (package / "REUSE.toml").write_text(REUSE)
    return True


def prepare(checkout: Checkout, folder: str, version: str, orphaned: bool) -> list[str]:
    """Bring an imported package to our conventions, as far as that needs no decision, and not
    committed; what was done, a line each."""
    package = checkout.root / folder
    done = [f"{folder}/PKGBUILD: our # Maintainer: line above the AUR's"]
    maintainers.credit_us(folder, orphaned)
    pkgbuild = package / "PKGBUILD"
    credits, rest = maintainers.header(pkgbuild.read_text())
    if not re.search(r"^# shellcheck shell=bash$", "\n".join(rest), re.MULTILINE):
        lines = "".join(credit.line() + "\n" for credit in credits)
        pkgbuild.write_text(lines + SHELLCHECK + "\n" + "\n".join(rest).lstrip("\n"))
    raise_pkgrel(package, f"Above the AUR's {version} and below its next release: TODO, why it's here")
    regenerate_srcinfo(package)
    srcinfo = Srcinfo.load(package)
    done.append(f"{folder}/PKGBUILD: the version {srcinfo.version()}; fill in the comment of its pkgrel")
    write_gitignore(package)
    if add_licence(package):
        done.append(
            f"{folder}/LICENSE, REUSE.toml: 0BSD, as the AUR's package names no licence; patches need theirs"
        )
    checks.run_sync(checkout, [folder], dry_run=False)
    done.append(f"{folder}: the .gitignore and the files of templates/package")
    link = f"[AUR package](https://aur.archlinux.org/pkgbase/{srcinfo.pkgbase})"
    row = f"{checks.readme_row(srcinfo, folder)}TODO: why it's here, and until when, instead of the {link} |"
    add_readme_row(checkout.root / "README.md", srcinfo.pkgbase, folder, row, LOCAL)
    done.append("README.md: its row; fill in why it's here")
    return done


def approve(record: dict[str, Any], clone: Path) -> review.Approval | None:
    """The review of a package to import, None if it wasn't approved. The import runs its PKGBUILD,
    and what's in the checkout is built without another review."""
    candidate = AurRegistry.candidate(record)
    item = approvals.pending(candidate, clone, None, "to import into local/")
    approved, _ = review.review([item]) if item else ({}, False)
    return approved.get(candidate.base)


def run_import(checkout: Checkout, name: str, no_review: bool, dry_run: bool) -> int:
    """Import a package of the AUR into local/, a subtree with the AUR's history, after its review.

    Then prepare, without committing it, what the first commit of ours has in any case (prepare).
    """
    require("local import", [("makepkg", "pacman")])
    record = aurweb.info([name]).get(name)
    if record is None:
        print(f"{name} isn't on the AUR", file=sys.stderr)
        return 1
    base, version = record["PackageBase"], record["Version"]
    folder = checkout.folder_for(LOCAL, base)
    if (checkout.root / folder).exists() or checkout.package_dir(base) is not None:
        print(f"{base} is a package of this repository already", file=sys.stderr)
        return 1
    if theirs := arch_version(name):
        print(
            f"Arch Linux has {name} ({theirs[1]}): pkgkiln-dev overrides add {name} imports that one",
            file=sys.stderr,
        )
        return 1
    if dry_run:
        print(f"Would review the AUR's {base} ({version}) and import it as {folder}")
        return 0
    if not ok("diff", "--quiet", "HEAD"):
        print("Commit your changes first: the import is a commit of its own", file=sys.stderr)
        return 1
    if not no_review and not review.interactive():
        print("The review needs a terminal; --no-review imports it without one", file=sys.stderr)
        return 1
    clone = lookup.fetch(base, mirror=False)
    approval = review.Approval(review.fetched_head(clone)) if no_review else approve(record, clone)
    if approval is None:
        print(f"{base}: not approved, so not imported", file=sys.stderr)
        return 1
    # The commit approved, which needn't be the last one
    git("fetch", "-q", str(clone), approval.commit)
    version = Srcinfo.parse(git("show", f"{approval.commit}:.SRCINFO")).version()
    message = (
        f"local: add the AUR's {base} packaging\n\n"
        f"The AUR's {base} ({version}) as a subtree with its history, the base of a\n"
        "package with changes of ours."
    )
    git("subtree", "add", *sign(), "-q", "-P", folder, approval.commit, "-m", message)
    if approval.patch:
        # The edit made in the review; its .SRCINFO comes from makepkg
        subprocess.run(
            [
                "git",
                "apply",
                "--whitespace=nowarn",
                f"--directory={folder}",
                f"--exclude={folder}/.SRCINFO",
                "-",
            ],
            input=patch_bytes(approval.patch),
            check=True,
        )
    done = prepare(checkout, folder, version, orphaned=not record.get("Maintainer"))
    print(
        f"Imported the AUR's {base} ({version}) as {folder}, with its history.\n"
        "Prepared for the first commit of your changes (not committed):\n- "
        + "\n- ".join(done)
        + f"\nThen make your changes; ./pkgkiln-dev check {base} says what else the conventions ask for. "
        f"Commit them as upgpkg: {base} {Srcinfo.load(checkout.root / folder).version()}"
    )
    return 0
