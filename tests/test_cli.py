"""The command table, the help, the dispatch and the completions."""

import subprocess
from pathlib import Path

import pytest

from pkgkiln import build, cli
from pkgkiln.completion import complete
from pkgkiln.repo import Checkout


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    # alpha and gamma in the PKGBUILDs' groups, which build takes as build groups
    groups = {
        "alpha": ["powershell-core", "powershell-full"],
        "local/gamma": ["powershell-full"],
        "overrides/delta": [],
    }
    for folder, names in groups.items():
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "PKGBUILD").write_text("pkgname=x\n")
        lines = "".join(f"\tgroups = {name}\n" for name in names)
        (tmp_path / folder / ".SRCINFO").write_text(f"pkgbase = x\n{lines}\npkgname = x\n")
    (tmp_path / "pkgkiln.toml").write_text('[readme]\nsections = ["Tools", "Other"]\n')
    return Checkout(tmp_path, tmp_path)


def run(checkout: Checkout, *argv: str, tool: str = cli.DEV) -> int:
    return cli.run(checkout.root, checkout.cwd, list(argv), tool)


def test_list(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "list") == 0
    assert capsys.readouterr().out == "alpha\nlocal/gamma\noverrides/delta\n"
    assert run(checkout, "list", "--local") == 0
    assert capsys.readouterr().out == "local/gamma\n"
    assert run(checkout, "list", "--groups") == 0
    assert capsys.readouterr().out == "powershell-core\npowershell-full\n"
    # --templates, its name before, still works
    assert run(checkout, "list", "--templates") == 0
    assert capsys.readouterr().out == "powershell-core\npowershell-full\n"


def test_usage_errors(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "nope") == 2
    assert "unknown command: nope" in capsys.readouterr().err
    # a command of the other program says where it is
    assert run(checkout, "push", tool=cli.USER) == 2
    assert "push is pkgkiln-dev's: pkgkiln dev push" in capsys.readouterr().err
    assert run(checkout, "sync", tool=cli.DEV) == 2
    assert "sync is pkgkiln's: pkgkiln sync" in capsys.readouterr().err


def test_dev(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    # pkgkiln dev COMMAND runs pkgkiln-dev's commands, as pkgkiln-dev
    assert run(checkout, "dev", "list", "--local", tool=cli.USER) == 0
    assert capsys.readouterr().out == "local/gamma\n"
    assert run(checkout, "dev", "push", "--help", tool=cli.USER) == 0
    assert capsys.readouterr().out.startswith("Usage: pkgkiln-dev push ")
    with pytest.raises(SystemExit) as exit_info:
        run(checkout, "list", "--bogus")
    assert exit_info.value.code == 2


def test_help(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "help") == 0
    text = capsys.readouterr().out
    assert text.startswith("Usage: pkgkiln-dev COMMAND")
    # one line per command, by its brief
    assert "  push         Check the packages, then push them to the AUR\n" in text
    assert all(len(line) <= cli.WIDTH for line in text.splitlines())
    assert run(checkout, "push", "--help") == 0
    page = capsys.readouterr().out
    assert page.startswith("Usage: pkgkiln-dev push [OPTION...] [PACKAGE...]\n")
    # paths and options aren't broken at their hyphens, paragraphs stay apart
    assert "refs/pkgkiln/pushed/PACKAGE" in page
    assert "\n\nRefuses, --dry-run included" in page
    assert "\nOptions:\n  --no-check " in page
    assert run(checkout, "overrides", "--help") == 0
    page = capsys.readouterr().out
    assert page.startswith("Usage: pkgkiln-dev overrides check|add|pull|remove\n")
    assert "\n  remove [--force] PACKAGE...  Remove overrides" in page
    # pkgkiln's overview, with its own commands
    assert run(checkout, "help", tool=cli.USER) == 0
    text = capsys.readouterr().out
    assert text.startswith("Usage: pkgkiln COMMAND")
    assert "  sync " in text
    assert "  push " not in text


def test_every_command_has_help(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    """--help and -h show the page of every command and subcommand, help's own included."""
    for tool in (cli.USER, cli.DEV):
        for name, command in cli.TABLE.commands.items():
            if command.hidden or name not in cli.commands_of(tool):
                continue
            for words in ([name], *([name, sub.name] for sub in command.subcommands)):
                for flag in ("--help", "-h"):
                    assert run(checkout, *words, flag, tool=tool) == 0, (words, flag)
                    out = capsys.readouterr().out
                    assert out.startswith(f"Usage: {tool} {' '.join(words)}"), (words, flag)


def test_help_pages_fit() -> None:
    """Every command's page, its subcommands' included, fits the width of the help."""
    for command in cli.TABLE.commands.values():
        pages = [cli.command_help(command)]
        pages += [cli.command_help(sub, f"{command.name} {sub.name}") for sub in command.subcommands]
        for page in pages:
            assert all(len(line) <= cli.WIDTH for line in page.splitlines()), command.name


def test_every_command_documented() -> None:
    visible = [name for name, command in cli.TABLE.commands.items() if not command.hidden]
    # every command is one of a program's, and every command of a program that isn't hidden is in
    # exactly one group of its overview
    assert set(cli.TABLE.commands) == cli.USER_COMMANDS | cli.DEV_COMMANDS
    for tool in (cli.USER, cli.DEV):
        grouped = [name for _, names in cli.GROUPS[tool] for name in names]
        assert sorted(grouped) == sorted(name for name in visible if name in cli.commands_of(tool)), tool
    for command in cli.TABLE.commands.values():
        assert command.help, command.name
        for sub in (command, *command.subcommands):
            # the briefs show in the overview and the completions, which cut at 60 characters
            assert sub.hidden or 0 < len(sub.brief) <= 60, sub.name
        for option in command.options:
            assert option.help, (command.name, option.names)


def candidates(checkout: Checkout, *words: str, tool: str = cli.DEV) -> list[str]:
    cli.TOOL = tool
    return [line.split("\t", 1)[0] for line in complete(checkout, list(words))]


def test_complete_commands(checkout: Checkout) -> None:
    assert "push" in candidates(checkout, "")
    assert candidates(checkout, "pu") == ["pull", "push", "publish"]
    assert "pins" in candidates(checkout, "p")
    assert candidates(checkout, "nope", "") == []
    # pkgkiln's commands, and pkgkiln-dev's after dev
    assert "push" not in candidates(checkout, "", tool=cli.USER)
    assert candidates(checkout, "s", tool=cli.USER) == ["search", "sync", "status"]
    assert "dev" in candidates(checkout, "", tool=cli.USER)
    assert candidates(checkout, "dev", "pu", tool=cli.USER) == ["pull", "push", "publish"]
    assert candidates(checkout, "dev", "push", "--exclude", "", tool=cli.USER) == ["alpha"]


def test_complete_options_and_values(checkout: Checkout) -> None:
    assert "--exclude" in candidates(checkout, "push", "--")
    assert candidates(checkout, "push", "--exclude", "") == ["alpha"]
    assert candidates(checkout, "build", "--target", "") == ["aarch64", "aarch64-native", "i686"]
    # zsh, fish and PowerShell pass --opt=value as one word, bash as three
    assert candidates(checkout, "build", "--target=aarch64-") == ["--target=aarch64-native"]
    assert candidates(checkout, "build", "--target", "=", "aarch64-") == ["aarch64-native"]
    assert candidates(checkout, "build", "--repo", "") == [":dirs"]
    # an option given once isn't offered again, one that repeats is
    assert "--force" not in candidates(checkout, "push", "--force", "--")
    assert "--exclude" in candidates(checkout, "push", "--exclude", "alpha", "--")


def test_complete_arguments(checkout: Checkout) -> None:
    assert candidates(checkout, "build", "") == [
        "powershell-core",
        "powershell-full",
        "alpha",
        "gamma",
        "delta",
    ]
    assert candidates(checkout, "publish", "") == ["gamma"]
    assert candidates(checkout, "overrides", "") == ["check", "add", "pull", "remove"]
    assert candidates(checkout, "overrides", "pull", "") == ["delta"]
    assert candidates(checkout, "completion", "") == ["bash", "zsh", "fish", "pwsh"]
    assert candidates(checkout, "completion", "bash", "") == []
    assert candidates(checkout, "commit-msg", "") == [":files"]


def test_command_names_are_unique() -> None:
    # A second command of a name would replace the first in the table unnoticed: refused
    table = cli.Table()
    table.add(cli.Command("x", "", "X"))
    with pytest.raises(ValueError, match="two commands are called x"):
        table.add(cli.Command("x", "", "Another X"))


def test_hidden_options_stay_out_of_the_help(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "build", "--help", tool=cli.USER) == 0
    page = capsys.readouterr().out
    assert "--keep" in page and "--stage" not in page and "--planned" not in page
    assert "--stage" not in candidates(checkout, "build", "--", tool=cli.USER)


def test_kind() -> None:
    from pkgkiln.repo import kind, package_name

    # Before the registry's layout, and after it
    assert [kind(f) for f in ("alpha", "local/gamma", "overrides/delta")] == ["aur", "local", "overrides"]
    assert [kind(f) for f in ("packages/aur/alpha", "packages/local/gamma", "packages/overrides/delta")] == [
        "aur",
        "local",
        "overrides",
    ]
    assert package_name("packages/local/gamma") == package_name("local/gamma") == "gamma"


def test_the_registry_layout(tmp_path: Path) -> None:
    for folder in ("packages/aur/alpha", "packages/local/gamma", "packages/overrides/delta"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "PKGBUILD").write_text("pkgname=x\n")
    checkout = Checkout(tmp_path, tmp_path)
    assert checkout.layout() == "packages"
    assert checkout.package_dirs() == [
        "packages/aur/alpha",
        "packages/local/gamma",
        "packages/overrides/delta",
    ]
    # By name, as before
    assert checkout.package_dir("gamma") == "packages/local/gamma"
    assert checkout.package_dir("packages/aur/alpha/") == "packages/aur/alpha"
    assert checkout.folder_for("overrides", "new") == "packages/overrides/new"
    assert checkout.select([], aur_only=True) == ["packages/aur/alpha"]
    # A folder of another name, from pkgkiln.toml
    (tmp_path / "pkgkiln.toml").write_text('[registry]\npackages = "pkgs"\n')
    assert checkout.layout() is None
    assert checkout.folder_for("aur", "new") == "new"


def test_readme_rows_link_the_folder() -> None:
    from pkgkiln import checks
    from pkgkiln.srcinfo import Srcinfo

    srcinfo = Srcinfo.parse("pkgbase = gamma\n\tpkgdesc = G\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = gamma\n")
    assert checks.readme_row(srcinfo, "packages/local/gamma") == "| [gamma](packages/local/gamma) | G | "
    assert checks.README_ROW.match("| [gamma](packages/local/gamma) | G |")
    assert checks.README_ROW.match("| [gamma](local/gamma) | G |")


def test_build_adds(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built: list[bool] = []

    def run_build(_checkout: Checkout, _names: object, settings: build.Build, _planned: object) -> int:
        built.append(settings.add)
        return 0

    system = build.SystemRepo("ours", checkout.root, checkout.root / "ours.db")
    monkeypatch.setattr(build, "run_build", run_build)
    monkeypatch.setattr(build.SystemRepo, "find", lambda name=None: system)

    def adds(*options: str, tool: str = cli.USER) -> bool:
        assert run(checkout, "build", "-n", *options, "alpha", tool=tool) == 0
        return built.pop()

    assert adds() and adds("--add") and adds("--dependants")
    assert not adds(tool=cli.DEV) and adds("--add", tool=cli.DEV)
    for test in (["--local"], ["--keep"], ["--sanitize=address"], ["--target", "i686"], ["--stage"]):
        assert not adds(*test)

    def none(name: str | None = None) -> None:
        raise build.BuildError("No local repository")

    # Without a repository, only a test build
    monkeypatch.setattr(build.SystemRepo, "find", none)
    capsys.readouterr()
    assert run(checkout, "build", "alpha", tool=cli.USER) != 0
    assert "pkgkiln-dev build makes a test build" in capsys.readouterr().err and not built
    assert not adds(tool=cli.DEV)


def test_unpublished(checkout: Checkout, tmp_path_factory: pytest.TempPathFactory) -> None:
    def git(root: object, *arguments: str) -> None:
        identity = ["-c", "user.name=Us", "-c", "user.email=us@example.org", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(root), *identity, *arguments], check=True, capture_output=True)

    git(checkout.root, "init", "-q")
    git(checkout.root, "add", "-A")
    git(checkout.root, "commit", "-q", "-m", "init")
    clone = tmp_path_factory.mktemp("registry")
    git(checkout.root, "clone", "-q", str(checkout.root), str(clone))
    assert build.unpublished(checkout, clone, ["alpha", "gamma"]) == []
    # Changed, committed or not
    (checkout.root / "alpha" / "PKGBUILD").write_text("pkgname=y\n")
    assert build.unpublished(checkout, clone, ["alpha", "gamma", "from-the-aur"]) == ["alpha"]
    git(checkout.root, "commit", "-q", "-a", "-m", "change it")
    assert build.unpublished(checkout, clone, ["alpha", "gamma"]) == ["alpha"]
    # The clone at a commit the checkout doesn't have
    git(clone, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    assert build.unpublished(checkout, clone, ["alpha"]) == []
