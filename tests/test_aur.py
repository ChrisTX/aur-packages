"""Publishing to the AUR: push and its records, adopt, publish; against local repositories."""

import subprocess
from pathlib import Path

import pytest

from pkgkiln import aur, cli, completion
from pkgkiln.repo import Checkout, SelectionError


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


def srcinfo(name: str, desc: str = "A package") -> str:
    return f"pkgbase = {name}\n\tpkgdesc = {desc}\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = {name}\n"


def add_package(root: Path, folder: str) -> None:
    (root / folder).mkdir(parents=True)
    (root / folder / ".SRCINFO").write_text(srcinfo(folder.split("/")[-1]))
    (root / folder / "PKGBUILD").write_text("# Maintainer: Us <us at example dot org>\npkgname=x\n")


def commit(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


README = """\
# Packages

### Other

| Package | Description | Version |
| --- | --- | --- |
| [alpha](https://aur.archlinux.org/packages/alpha) | A package | x |
| [gamma](https://aur.archlinux.org/packages/gamma) | A package | x |

### Not on the AUR

| Package | Description | Why |
| --- | --- | --- |
| [beta](local/beta) | A package | testing |
"""


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checkout:
    """A repository with alpha at the top level and beta in local/, and an empty fake AUR."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "master")
    for key, value in (("user.name", "Us"), ("user.email", "us@example.org"), ("commit.gpgsign", "false")):
        git(root, "config", key, value)
    add_package(root, "alpha")
    add_package(root, "local/beta")
    (root / "README.md").write_text(README)
    commit(root, "init")
    (tmp_path / "aur").mkdir()
    monkeypatch.setenv("PKGKILN_AUR", f"file://{tmp_path / 'aur'}")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.chdir(root)
    return Checkout(root, root)


def fake_aur(checkout: Checkout, base: str, *files: tuple[str, str]) -> str:
    """The AUR's repository of a package, with a commit of the files given (none: empty)."""
    bare = Path(str(checkout.root.parent / "aur" / f"{base}.git"))
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(bare)], check=True)
    if not files:
        return ""
    work = checkout.root.parent / f"aur-work-{base}"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    for key, value in (
        ("user.name", "Them"),
        ("user.email", "them@example.org"),
        ("commit.gpgsign", "false"),
    ):
        git(work, "config", key, value)
    for name, content in files:
        (work / name).write_text(content)
    commit(work, "Initial upload")
    git(work, "push", "-q", "origin", "HEAD:master")
    return git(work, "rev-parse", "HEAD")


def test_push_needed(checkout: Checkout) -> None:
    root = checkout.root
    assert aur.push_needed("alpha")
    git(root, "update-ref", aur.pushed_ref("alpha"), "HEAD")
    assert not aur.push_needed("alpha")
    # a commit elsewhere doesn't count, one of the package does
    (root / "README.md").write_text("changed\n")
    commit(root, "README.md: change it")
    assert not aur.push_needed("alpha")
    (root / "alpha" / "PKGBUILD").write_text("pkgname=y\n")
    commit(root, "alpha: change it")
    assert aur.push_needed("alpha")
    # a merge that joins a history to the package counts, although its files stay as they are
    git(root, "update-ref", aur.pushed_ref("alpha"), "HEAD")
    tree = git(root, "rev-parse", "HEAD^{tree}")
    other = git(root, "commit-tree", "-m", "other history", tree)
    joined = git(root, "commit-tree", "-p", "HEAD", "-p", other, "-m", "join\n\ngit-subtree-dir: alpha", tree)
    git(root, "merge", "-q", "--ff-only", joined)
    assert aur.push_needed("alpha")


def aur_master(checkout: Checkout, base: str) -> str:
    """The fake AUR's master of a package, empty if it has none."""
    result = subprocess.run(
        [
            "git",
            "--git-dir",
            str(checkout.root.parent / "aur" / f"{base}.git"),
            "rev-parse",
            "-q",
            "--verify",
            "master",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def test_push(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    add_package(checkout.root, "gamma")
    commit(checkout.root, "gamma: add it")
    fake_aur(checkout, "alpha")
    fake_aur(checkout, "gamma")
    assert aur.run_push(checkout, [], [], no_check=True, force=False, dry_run=True) == 0
    assert "Would check and push: alpha gamma" in capsys.readouterr().out
    assert aur_master(checkout, "alpha") == ""
    assert aur.run_push(checkout, [], ["gamma"], no_check=True, force=False, dry_run=False) == 0
    # The AUR's master is the package's history, HEAD's subtree, as git subtree push pushes it
    assert aur_master(checkout, "alpha") == git(checkout.root, "subtree", "split", "-q", "-P", "alpha")
    assert aur_master(checkout, "gamma") == ""
    assert git(checkout.root, "rev-parse", aur.pushed_ref("alpha")) == git(checkout.root, "rev-parse", "HEAD")
    assert aur.run_push(checkout, ["alpha"], [], no_check=True, force=False, dry_run=False) == 0
    assert "Nothing new since the last push of 1 package" in capsys.readouterr().out
    # the excluded package that isn't one is named, not the first
    with pytest.raises(SelectionError, match="Not a package: nope"):
        aur.run_push(checkout, [], ["gamma", "nope"], no_check=True, force=False, dry_run=False)


def test_push_refuses_a_history_without_the_package(
    checkout: Checkout, capsys: pytest.CaptureFixture[str]
) -> None:
    root = checkout.root
    # The package was at the top level, then in local/, and a branch moves it back while master
    # moves on: git subtree split takes master's side of the merge, without the package, as it is
    add_package(root, "gamma")
    commit(root, "gamma: add it")
    added = git(root, "rev-parse", "HEAD")
    git(root, "mv", "gamma", "local/gamma")
    commit(root, "gamma: move it to local/")
    git(root, "switch", "-q", "-c", "side")
    git(root, "mv", "local/gamma", "gamma")
    commit(root, "gamma: move it back")
    git(root, "switch", "-q", "master")
    (root / "README.md").write_text(README + "\nchanged\n")
    commit(root, "README.md: change it")
    git(root, "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    assert aur.run_push(checkout, ["gamma"], [], no_check=True, force=False, dry_run=True) == 1
    assert "gamma: its history for the AUR has a commit without" in capsys.readouterr().err
    # A join commit on top says where the package's history is, as publish's does
    split = git(root, "subtree", "split", "-q", "-P", "gamma", added)
    message = f"join\n\ngit-subtree-dir: gamma\ngit-subtree-mainline: {git(root, 'rev-parse', 'HEAD')}\n"
    message += f"git-subtree-split: {split}\n"
    joined = git(root, "commit-tree", "-p", "HEAD", "-p", split, "-m", message, "HEAD^{tree}")
    git(root, "merge", "-q", "--ff-only", joined)
    assert aur.split_problem("gamma") is None
    fake_aur(checkout, "gamma")
    assert aur.run_push(checkout, ["gamma"], [], no_check=True, force=False, dry_run=False) == 0
    assert aur_master(checkout, "gamma") == split


def test_push_takes_what_the_aur_has(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = checkout.root
    monkeypatch.setattr(aur, "adopt_maintainers", lambda package, head: None)
    # An adopted package whose history on the AUR starts without a .SRCINFO
    old = fake_aur(checkout, "alpha", ("PKGBUILD", "pkgname=alpha\n"))
    assert aur.run_adopt(checkout, ["alpha"], dry_run=False) == 0
    assert git(root, "ls-tree", "--name-only", old) == "PKGBUILD"
    assert aur.run_push(checkout, ["alpha"], [], no_check=True, force=False, dry_run=False) == 0
    assert aur_master(checkout, "alpha") == subtree_split(root, "alpha")
    # A new commit without one is still refused
    git(root, "rm", "-q", "alpha/.SRCINFO")
    commit(root, "alpha: drop its .SRCINFO")
    (root / "alpha" / ".SRCINFO").write_text(srcinfo("alpha"))
    commit(root, "alpha: add it again")
    capsys.readouterr()
    assert aur.run_push(checkout, ["alpha"], [], no_check=True, force=False, dry_run=False) == 1
    assert "without .SRCINFO, which the AUR refuses" in (error := capsys.readouterr().err)
    assert "alpha: drop its .SRCINFO" in error


def test_adopt(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    adopted: list[tuple[str, str]] = []
    monkeypatch.setattr(aur, "adopt_maintainers", lambda package, head: adopted.append((package, head)))
    head = fake_aur(checkout, "alpha", ("PKGBUILD", "pkgname=alpha\n"))
    assert aur.run_adopt(checkout, ["alpha"], dry_run=True) == 0
    assert "would merge the AUR's" in capsys.readouterr().out
    assert aur.run_adopt(checkout, ["alpha"], dry_run=False) == 0
    split = git(checkout.root, "subtree", "split", "-q", "-P", "alpha")
    git(checkout.root, "merge-base", "--is-ancestor", head, split)
    assert adopted == [("alpha", head)]
    # a second time, it's on top already
    assert aur.run_adopt(checkout, ["alpha"], dry_run=False) == 0
    assert "already on top of the AUR's" in capsys.readouterr().out


def test_publish(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    root = checkout.root
    (root / "local" / "beta" / "PKGBUILD").write_text("pkgname=beta\n")
    commit(root, "beta: change it")
    fake_aur(checkout, "beta")
    # Not a section of pkgkiln.toml (without one: Other only), and one without a table in README.md
    assert aur.run_publish(checkout, ["beta"], "Nope", adopt=False, dry_run=False) == 2
    (root / "pkgkiln.toml").write_text('[readme]\nsections = ["Tables", "Other"]\n')
    assert aur.run_publish(checkout, ["beta"], "Tables", adopt=False, dry_run=False) == 1
    (root / "pkgkiln.toml").unlink()
    assert aur.run_publish(checkout, ["beta"], "Other", adopt=False, dry_run=False) == 0
    assert "beta: moved out of local/ with a history of 2 commits" in capsys.readouterr().out
    assert (root / "beta" / "PKGBUILD").exists()
    assert not (root / "local" / "beta").exists()
    readme = (root / "README.md").read_text()
    # the row moves into the section's table, in order, and becomes the AUR's
    assert readme.index("[alpha]") < readme.index("[beta](https://aur.archlinux.org/packages/beta)")
    assert readme.index("[beta]") < readme.index("[gamma]")
    assert "(local/beta)" not in readme
    # the subtree push pushes has the package's commits, and starts at its first one in local/
    split = git(root, "subtree", "split", "-q", "-P", "beta")
    assert git(root, "rev-list", "--count", split) == "2"


def test_readme_move_row(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text(README)
    aur.readme_move_row(readme, "beta", "Other", "| [beta](x) | B | y |", "local/beta")
    lines = readme.read_text().splitlines()
    assert lines[6:9] == [
        "| [alpha](https://aur.archlinux.org/packages/alpha) | A package | x |",
        "| [beta](x) | B | y |",
        "| [gamma](https://aur.archlinux.org/packages/gamma) | A package | x |",
    ]
    with pytest.raises(SelectionError):
        aur.readme_move_row(readme, "zeta", "Not on the AUR", "| [zeta](x) |", "local/zeta")


def test_pull(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    root = checkout.root
    fake_aur(checkout, "alpha")
    assert aur.run_push(checkout, ["alpha"], [], no_check=True, force=False, dry_run=False) == 0
    # Someone else pushes a change to the AUR
    work = root.parent / "aur-elsewhere"
    subprocess.run(
        ["git", "clone", "-q", str(root.parent / "aur" / "alpha.git"), str(work)],
        check=True,
        capture_output=True,
    )
    for key, value in (
        ("user.name", "Them"),
        ("user.email", "them@example.org"),
        ("commit.gpgsign", "false"),
    ):
        git(work, "config", key, value)
    (work / "PKGBUILD").write_text((work / "PKGBUILD").read_text() + "# theirs\n")
    commit(work, "their change")
    git(work, "push", "-q", "origin", "HEAD:master")
    assert aur.run_pull(checkout, ["alpha"], dry_run=True) == 0
    assert "Would pull alpha from" in capsys.readouterr().out
    assert aur.run_pull(checkout, ["alpha"], dry_run=False) == 0
    assert "# theirs" in (root / "alpha" / "PKGBUILD").read_text()
    assert git(root, "log", "-1", "--format=%s") == "Merge subtree 'alpha'"


def subtree_split(root: Path, folder: str) -> str:
    return git(root, "subtree", "split", "-q", "-P", folder)


def merge_other_history(root: Path, *parents: str) -> None:
    """A merge that leaves the files as they are, as the join of another package's history."""
    tree = git(root, "rev-parse", "HEAD^{tree}")
    other = git(root, "commit-tree", *(f"-p{parent}" for parent in parents), "-m", "other", tree_of(root))
    git(
        root, "merge", "-q", "--ff-only", git(root, "commit-tree", "-pHEAD", f"-p{other}", "-m", "join", tree)
    )


def tree_of(root: Path) -> str:
    """A tree without any package."""
    blob = git(root, "rev-parse", "HEAD:README.md")
    return subprocess.run(
        ["git", "-C", str(root), "mktree"],
        input=f"100644 blob {blob}\tREADME.md\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_quick_split(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    root = checkout.root
    package = root / "alpha" / "PKGBUILD"
    # Without a join: from the commit that added it, also with another package's history merged
    package.write_text("pkgname=a\n")
    commit(root, "alpha: change it\n\nWith a body: ümläut\n\nCo-Authored-By: Them <them@example.org>")
    merge_other_history(root)
    package.write_text("pkgname=b\n")
    commit(root, "alpha: change it again")
    first = subtree_split(root, "alpha")
    assert aur.quick_split("alpha") == first
    # With one: from there
    message = f"join\n\ngit-subtree-dir: alpha\ngit-subtree-mainline: {git(root, 'rev-parse', 'HEAD')}\ngit-subtree-split: {first}"
    tree = git(root, "rev-parse", "HEAD^{tree}")
    git(
        root,
        "merge",
        "-q",
        "--ff-only",
        git(root, "commit-tree", "-pHEAD", f"-p{first}", "-m", message, tree),
    )
    package.write_text("pkgname=c\n")
    commit(root, "alpha: change it once more")
    (root / "README.md").write_text("changed\n")
    commit(root, "README.md: change it")
    merge_other_history(root)
    assert aur.quick_split("alpha") == subtree_split(root, "alpha")
    assert git(root, "rev-parse", f"{aur.quick_split('alpha')}^") == first
    aur.split_all(["alpha"])
    assert capsys.readouterr().err == ""
    # A side with the commits the join names is git subtree's to work out, and a branch as well
    before = git(root, "rev-parse", "HEAD")
    merge_other_history(root, first)
    assert aur.quick_split("alpha") is None
    git(root, "reset", "-q", "--hard", before)
    git(root, "checkout", "-q", "-b", "side", "HEAD~1")
    package.write_text("pkgname=d\n")
    commit(root, "alpha: change it on a branch")
    git(root, "checkout", "-q", "master")
    git(root, "merge", "-q", "--no-ff", "-m", "merge", "side")
    assert aur.quick_split("alpha") is None
    assert aur.split_all(["alpha"]) == {"alpha": (subtree_split(root, "alpha"), None)}
    assert "Working out the AUR history of alpha" in capsys.readouterr().err


def test_completes_names(checkout: Checkout, monkeypatch: pytest.MonkeyPatch) -> None:
    folders = ["packages/aur/alpha", "packages/aur/alto", "packages/local/beta"]
    monkeypatch.setattr(Checkout, "package_dirs", lambda self: folders)
    monkeypatch.setattr(Checkout, "groups", lambda self: {"alps": []})
    monkeypatch.setattr(cli, "TOOL", cli.DEV)

    def completed(*words: str) -> list[str]:
        return completion.complete(checkout, words)

    assert completed("push", "al") == ["alpha", "alto"]
    assert completed("push", "") == ["alpha", "alto"]
    assert completed("push", "--exclude=alp") == ["--exclude=alpha"]
    # A folder once one is typed, also its start
    assert completed("push", "packages/aur/alp") == ["packages/aur/alpha"]
    assert completed("push", "pack") == ["packages/aur/alpha", "packages/aur/alto"]
    monkeypatch.setattr(cli, "TOOL", cli.USER)
    assert completed("dev", "push", "alp") == ["alpha"]
    monkeypatch.setattr(cli, "TOOL", cli.USER)
    assert completed("build", "al") == ["alps", "alpha", "alto"]
