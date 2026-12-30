"""Publishing to the AUR: pull, push, adopt, and publish (moving a package of local/ to the top level)."""

import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pkgkiln import checks, maintainers, state
from pkgkiln.git import aur_head, aur_push_url, aur_url, git, ok, sign, write_commit
from pkgkiln.git import run as run_git
from pkgkiln.repo import AUR, LOCAL, Checkout, SelectionError, kind, package_name
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.tools import hook_runner_tool, require


def run_pull(checkout: Checkout, packages: Sequence[str], dry_run: bool) -> int:
    """Pull the packages from the AUR, as aurpublish --pull did: the subtree's history rejoined, then
    the AUR's master merged into it (git subtree pull), signed if commits are."""
    for package in checkout.select(packages, aur_only=True):
        pkgbase = Srcinfo.parse(git("show", f"HEAD:{package}/.SRCINFO")).pkgbase
        if dry_run:
            print(f"Would pull {package} from {aur_url(pkgbase)}")
            continue
        if run_git("subtree", "split", "-q", "-P", package, "--rejoin", *sign()):
            return 1
        if run_git(
            "subtree",
            "pull",
            "-P",
            package,
            aur_url(pkgbase),
            "master",
            "-m",
            f"Merge subtree '{package}'",
            *sign(),
        ):
            return 1
    return 0


def pushed_ref(package: str) -> str:
    """The ref that records the commit whose subtree of the package push pushed last, by the
    package's name, the same in either layout."""
    return f"refs/pkgkiln/pushed/{package_name(package)}"


def push_needed(package: str) -> bool:
    """Whether HEAD's subtree of the package, what push pushes, can differ from the last pushed.

    No push recorded, a rewritten history, commits since that change the package, or a merge that
    joins a history to it (adopt's, publish's, git subtree's), which leaves its files as they are.
    Not --full-history: it would count every merge of a history without the package, like the
    subtree pulls of overrides/, for all packages.
    """
    # refs/aur-packages/pushed/ is where aur-packages, pkgkiln's name before, recorded them
    for ref in (pushed_ref(package), f"refs/aur-packages/pushed/{package_name(package)}"):
        try:
            pushed = git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
            break
        except subprocess.CalledProcessError:
            continue
    else:
        return True
    if not ok("merge-base", "--is-ancestor", pushed, "HEAD"):
        return True
    if git("rev-list", "-n", "1", f"{pushed}..HEAD", "--", package):
        return True
    joined = git("rev-list", "-n", "1", "--merges", f"--grep=^git-subtree-dir: {package}$", f"{pushed}..HEAD")
    return bool(joined)


def split_problem(package: str) -> str | None:
    """What the AUR would refuse in the history push pushes, HEAD's subtree of the package (split)."""
    return split(package)[1]


def joined(package: str) -> tuple[str, str] | None:
    """The newest commit that joins a history to the package (adopt's, publish's), and that history."""
    found = git(
        "log", "-1", "--first-parent", f"--grep=^git-subtree-dir: {package}$",
        "--format=%H %(trailers:key=git-subtree-split,valueonly,separator=%x20)",
    ).split()  # fmt: skip
    if len(found) != 2 or not ok("merge-base", "--is-ancestor", found[1], found[0]):
        return None
    return found[0], found[1]


def quick_split(package: str) -> str | None:
    """The history push pushes, as git subtree split makes it, from the newest commit that joins one
    to the package and the commits since, or from the commit that added it. None where that takes git
    subtree, which goes through every commit of the repository, for most of a minute: where a merge
    since brought in more than the history of something else.
    """
    join = joined(package)
    head = join[1] if join else None
    if join and git("rev-parse", f"{head}^{{tree}}") != git("rev-parse", f"{join[0]}:{package}"):
        return None
    since = f"{join[0]}..HEAD" if join else "HEAD"
    mainline = [
        line.split()
        for line in git("rev-list", "--first-parent", "--reverse", "--parents", since).splitlines()
    ]
    # What merges brought in has to be the history of something else: without the package at any time,
    # and without the commits the package's joins name, from which git subtree goes on
    if sides := [side for _, *parents in mainline for side in parents[1:]]:
        if git("rev-list", "-n", "1", "--full-history", *sides, "--", package):
            return None
        named = git(
            "log", f"--grep=^git-subtree-dir: {package}$",
            "--format=%(trailers:key=git-subtree-mainline,key=git-subtree-split,valueonly)",
        ).split()  # fmt: skip
        if named and set(named) & set(git("rev-list", *sides).splitlines()):
            return None
    changes = set(git("rev-list", "--first-parent", since, "--", package).splitlines())
    for commit, *parents in mainline:
        if commit not in changes:
            continue
        if len(parents) > 1:
            return None
        try:
            tree = git("rev-parse", "-q", "--verify", f"{commit}:{package}")
        except subprocess.CalledProcessError:
            # Removed for a while
            return None
        head = write_commit(commit, tree, head)
        if head is None:
            return None
    return head


def split_all(packages: Sequence[str]) -> dict[str, tuple[str, str | None]]:
    """split for each package, several at once, saying so where it takes long."""
    with ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) // 2))) as pool:
        heads = dict(zip(packages, pool.map(quick_split, packages), strict=True))
        if slow := [package_name(package) for package, head in heads.items() if head is None]:
            print(
                f"Working out the AUR history of {' '.join(slow)} from the whole repository, "
                "which can take a minute or more...",
                file=sys.stderr,
                flush=True,
            )
        return dict(zip(packages, pool.map(lambda p: split(p, heads[p]), packages), strict=True))


def published_head(package: str, head: str) -> str | None:
    """The AUR's master of the package where the history head goes on from it, else None: the AUR
    doesn't have the package, has another history of it, or can't be reached."""
    try:
        pkgbase = Srcinfo.parse(git("show", f"HEAD:{package}/.SRCINFO")).pkgbase
    except subprocess.CalledProcessError:
        return None
    published = aur_head(pkgbase)
    if published and ok("merge-base", "--is-ancestor", published, head):
        return published
    return None


def split(package: str, head: str | None = None) -> tuple[str, str | None]:
    """The history push pushes, HEAD's subtree of the package, and what the AUR would refuse in it.

    The AUR takes no new commit without a PKGBUILD and a .SRCINFO; those it has already, some from
    before it asked for them, it doesn't look at again. git subtree split takes a commit
    without the package's folder as it is, with the whole repository's history: one side of a merge
    without the package, e.g. of a branch that published it, if no join commit (git-subtree-split:)
    says where the package's history is. head is that history, where it's known already.
    """
    head = head or git("subtree", "split", "-q", "-P", package)
    commits = git("rev-list", head).splitlines()
    files = (".SRCINFO", "PKGBUILD")
    objects = "".join(f"{commit}:{name}\n" for commit in commits for name in files)
    result = subprocess.run(
        ["git", "cat-file", "--batch-check"], input=objects, capture_output=True, text=True, check=True
    )
    missing = [
        line.removesuffix(" missing").split(":", 1)
        for line in result.stdout.splitlines()
        if line.endswith(" missing")
    ]
    if missing and (published := published_head(package, head)):
        known = set(git("rev-list", published).splitlines())
        missing = [[commit, name] for commit, name in missing if commit not in known]
    if missing:
        commit, name = missing[0]
        return head, (
            f"{package}: its history for the AUR has a commit without {name}, which the AUR refuses: "
            f"{git('log', '-1', '--format=%h %s', commit)}. A merge with a side without the package "
            "brings the whole repository's history into it; a join commit (git-subtree-dir:, "
            "git-subtree-mainline:, git-subtree-split:) on top says where the package's history is"
        )
    return head, None


def run_push(
    checkout: Checkout,
    packages: Sequence[str],
    exclude: Sequence[str],
    no_check: bool,
    force: bool,
    dry_run: bool,
) -> int:
    """Check, then push the packages to the AUR, those with commits since their last push."""
    if not no_check:
        require("push (the checks)", [hook_runner_tool()])
    excluded = set()
    for name in exclude:
        folder = checkout.package_dir(name)
        if folder is None:
            raise SelectionError(f"Not a package: {name}")
        excluded.add(folder)
    selected = [p for p in checkout.select(packages, aur_only=True) if p not in excluded]
    pushing = [p for p in selected if force or push_needed(p)]
    unchanged = [p for p in selected if p not in pushing]
    if unchanged:
        plural = "" if len(unchanged) == 1 else "s"
        print(
            f"Nothing new since the last push of {len(unchanged)} package{plural} (--force pushes them anyway): "
            + " ".join(unchanged)
        )
    if not pushing:
        return 0
    splits = split_all(pushing)
    if problems := [problem for _, problem in splits.values() if problem]:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if dry_run:
        print("Would check and push: " + " ".join(pushing))
        for package in pushing:
            pkgbase = Srcinfo.parse(git("show", f"HEAD:{package}/.SRCINFO")).pkgbase
            print(f"  {package}: {splits[package][0][:12]} to {aur_push_url(pkgbase)} master")
        return 0
    if not no_check and checks.run_check(checkout, pushing, manual=False):
        return 1
    head = git("rev-parse", "HEAD")
    for package in pushing:
        # What git subtree push does, with the split checked above: its history as the AUR's master
        pkgbase = Srcinfo.parse(git("show", f"HEAD:{package}/.SRCINFO")).pkgbase
        if run_git("push", aur_push_url(pkgbase), f"{splits[package][0]}:refs/heads/master"):
            return 1
        git("update-ref", "-m", "pkgkiln-dev push", pushed_ref(package), head)
        # The tray's update list, which only the next check would clear otherwise; push pushes
        # HEAD's subtree, so HEAD's version
        state.forget_pushed(pkgbase, Srcinfo.parse(git("show", f"HEAD:{package}/.SRCINFO")).version())
    return 0


def merge_message(package: str, base: str, head: str, mainline: str, split: str) -> str:
    return (
        f"{package}: merge the earlier history of {base} on the AUR\n\n"
        f"- The AUR only accepts pushes on top of its history of {base} ({head[:7]}): the\n"
        "  package's history merges it, with the package's files unchanged\n\n"
        f"git-subtree-dir: {package}\ngit-subtree-mainline: {mainline}\ngit-subtree-split: {split}\n"
    )


def adopt_maintainers(package: str, head: str) -> None:
    """The AUR's maintainers as # Maintainer:, its other lines as # Contributor:, left to commit."""
    with tempfile.NamedTemporaryFile("w", suffix=".PKGBUILD") as previous:
        previous.write(git("show", f"{head}:PKGBUILD") + "\n")
        previous.flush()
        maintainers.adopt(package, previous.name)


def run_adopt(checkout: Checkout, packages: Sequence[str], dry_run: bool) -> int:
    """Merge the AUR's history of each package into the history push pushes, the package's subtree.

    A merge of the subtree's history and the AUR's head with the subtree's files, recorded like git
    subtree split --rejoin, so that later splits build on it.
    """
    if not packages:
        print("Usage: pkgkiln-dev adopt PACKAGE...", file=sys.stderr)
        return 2
    signing = sign()
    for package in checkout.select(packages, aur_only=True):
        base = Srcinfo.load(checkout.root / package).pkgbase
        head = aur_head(base)
        if head is None:
            print(f"{package}: couldn't reach the AUR", file=sys.stderr)
            return 1
        if not head:
            print(f"{package}: not on the AUR, nothing to adopt")
            continue
        git("fetch", "-q", aur_url(base), "master")
        split = git("subtree", "split", "-q", "-P", package)
        if ok("merge-base", "--is-ancestor", head, split):
            print(f"{package}: already on top of the AUR's {head[:7]}")
            continue
        if dry_run:
            print(f"{package}: would merge the AUR's {head[:7]} into its history")
            continue
        merge = git(
            "commit-tree", *signing, "-p", split, "-p", head,
            "-m", f"Merge the earlier history of {base} on the AUR", f"{split}^{{tree}}",
        )  # fmt: skip
        mainline = git("rev-parse", "HEAD")
        rejoin = git(
            "commit-tree", *signing, "-p", "HEAD", "-p", merge, "HEAD^{tree}",
            stdin=merge_message(package, base, head, mainline, merge),
        )  # fmt: skip
        git("merge", "-q", "--ff-only", rejoin)
        print(f"{package}: now on top of the AUR's {head[:7]}")
        # Its maintainers on the AUR as # Maintainer:, the AUR's other lines as # Contributor:
        adopt_maintainers(package, head)
    return 0


def readme_move_row(readme: Path, base: str, section: str, row: str, folder: str) -> None:
    """Move the row of a package of local/ (in its folder) into the table under ### section, in
    alphabetical order."""
    lines = [
        line for line in readme.read_text().splitlines() if not line.startswith(f"| [{base}]({folder}) |")
    ]
    start = lines.index(f"### {section}")
    table = []
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("### "):
            break
        if lines[index].startswith("| ["):
            table.append(index)
    if not table:
        raise SelectionError(f"README.md: no table under ### {section}")
    names = {index: lines[index][3:].split("]", 1)[0] for index in table}
    at = next((index for index in table if base.encode() <= names[index].encode()), table[-1] + 1)
    lines.insert(at, row)
    readme.write_text("\n".join(lines) + "\n")


def history_in(old: str, split: str, signing: list[str]) -> str:
    """The package's commits in local/ (split) on top of its history at the top level (old).

    The same changes, messages and authors; the commit of the move to local/ changes nothing in the
    package and is left out.
    """
    tip = old
    for commit in git("rev-list", "--reverse", split).splitlines():
        tree = git("rev-parse", f"{commit}^{{tree}}")
        if tip and git("rev-parse", f"{tip}^{{tree}}") == tree:
            continue
        author = git("log", "-1", "--format=%an%x00%ae%x00%ad", "--date=raw", commit).split("\0")
        env = {"GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1], "GIT_AUTHOR_DATE": author[2]}
        parents = ["-p", tip] if tip else []
        message = git("log", "-1", "--format=%B", commit)
        tip = git("commit-tree", *signing, *parents, tree, stdin=message + "\n", env=env)
    return tip


def run_publish(checkout: Checkout, packages: Sequence[str], section: str, adopt: bool, dry_run: bool) -> int:
    """Move packages of local/ to the top level, with the history push pushes, and commit.

    The package's earlier history at the top level, if it had one (the AUR's included), followed by
    its commits in local/. A plain git mv would leave it with a history starting at the move. Its
    row in README.md moves into the table of the section.
    """
    root = checkout.root
    readme = root / "README.md"
    if not packages:
        print("Usage: pkgkiln-dev publish [--section SECTION] [--adopt] PACKAGE...", file=sys.stderr)
        return 2
    if section not in checkout.config().sections:
        print(
            f"Not a section of pkgkiln.toml: {section} ({', '.join(checkout.config().sections)})",
            file=sys.stderr,
        )
        return 2
    if f"### {section}" not in readme.read_text().splitlines():
        print(f"README.md has no table of AUR packages under ### {section}", file=sys.stderr)
        return 1
    # The commits are made from the index, and README.md is rewritten
    if not ok("diff", "--cached", "--quiet") or not ok("diff", "--quiet", "--", "README.md"):
        print("Commit or unstage the staged changes and README.md's first", file=sys.stderr)
        return 1
    selected = checkout.select(packages)
    for folder in selected:
        name = package_name(folder)
        if kind(folder) != LOCAL:
            raise SelectionError(f"Not a package of local/: {folder}")
        if (root / checkout.folder_for(AUR, name)).exists():
            raise SelectionError(f"{name} exists among the AUR's packages already")
        if not ok("diff", "--quiet", "HEAD", "--", folder):
            raise SelectionError(f"{folder} has uncommitted changes")
        # Its .1 of local/, above the AUR's, has no reason on the AUR
        if problem := checks.pkgrel_problem(Srcinfo.load(root / folder)):
            raise SelectionError(f"{folder}: {problem}, in a commit before publishing it")
    signing = sign()
    for folder in selected:
        name = package_name(folder)
        destination = checkout.folder_for(AUR, name)
        base = Srcinfo.load(root / folder).pkgbase
        # Its earlier history among the AUR's packages: up to the last commit that had it there, the
        # parent of the one that moved it to local/; in the registry's layout, else at the top level
        old = ""
        for earlier in dict.fromkeys((destination, name)):
            if last := git("log", "-1", "--format=%H", "--", earlier):
                if not ok("cat-file", "-e", f"{last}:{earlier}/PKGBUILD"):
                    last += "^"
                old = git("subtree", "split", "-q", "-P", earlier, last)
                break
        split = git("subtree", "split", "-q", "-P", folder)
        head = aur_head(base)
        if head is None:
            print(f"{name}: couldn't reach the AUR", file=sys.stderr)
            return 1
        if dry_run:
            print(
                f"{name}: would move out of local/ into ### {section}"
                + (", merging the AUR's history" if head else "")
            )
            continue
        # One imported from the AUR (local import) has the AUR's history in its own: kept as it is,
        # as the AUR only takes a push on top of its very commits
        tip = split if joined(folder) else history_in(old, split, signing)
        # The AUR only accepts it on top of its own history of the package
        if head and not (
            ok("cat-file", "-e", f"{head}^{{commit}}") and ok("merge-base", "--is-ancestor", head, tip)
        ):
            if not adopt:
                print(
                    f"{name}: the AUR's {base} ({head[:7]}) isn't part of its history; once it's yours on the "
                    "AUR, publish it with --adopt",
                    file=sys.stderr,
                )
                return 1
            git("fetch", "-q", aur_url(base), "master")
            tip = git(
                "commit-tree", *signing, "-p", tip, "-p", head,
                "-m", f"Merge the earlier history of {base} on the AUR", f"{tip}^{{tree}}",
            )  # fmt: skip
        else:
            head = ""
        (root / destination).parent.mkdir(parents=True, exist_ok=True)
        git("mv", folder, destination)
        readme_move_row(
            readme, base, section, checks.readme_row(Srcinfo.load(root / destination), destination), folder
        )
        git("add", "README.md")
        if run_git("commit", "-q", "-m", f"{name}: move out of local/ to publish it on the AUR"):
            print(f"{name}: not moved, the checks failed", file=sys.stderr)
            git("mv", destination, folder)
            git("restore", "--staged", "--worktree", "README.md")
            return 1
        move = git("rev-parse", "HEAD")
        earlier = "its earlier history at the top level, then " if old else ""
        message = (
            f"{name}: join its history for the AUR\n\n"
            f"- push pushes the package's history: {earlier}its\n  commits in local/\n\n"
            f"git-subtree-dir: {destination}\ngit-subtree-mainline: {move}\ngit-subtree-split: {tip}\n"
        )
        rejoin = git("commit-tree", *signing, "-p", move, "-p", tip, f"{move}^{{tree}}", stdin=message)
        git("merge", "-q", "--ff-only", rejoin)
        count = int(git("rev-list", "--count", tip))
        print(
            f"{name}: moved out of local/ with a history of {count} commit{'' if count == 1 else 's'}; "
            f"push it with ./pkgkiln-dev push {name}"
        )
        if head:
            adopt_maintainers(destination, head)
    return 0
