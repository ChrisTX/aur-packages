"""The command table, the help, the dispatch and the completions."""

from pathlib import Path

import pytest

from aur_packages import cli
from aur_packages.completion import complete
from aur_packages.repo import Checkout


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    for folder in ("alpha", "local/gamma", "overrides/delta"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "PKGBUILD").write_text("pkgname=x\n")
    (tmp_path / "pkgkiln.toml").write_text(
        '[readme]\nsections = ["Tools", "Other"]\n\n'
        '[build.groups]\npowershell-core = ["alpha"]\npowershell-full = ["alpha", "gamma"]\n'
    )
    return Checkout(tmp_path, tmp_path)


def run(checkout: Checkout, *argv: str) -> int:
    return cli.run(checkout.root, checkout.cwd, list(argv))


def test_list(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "list") == 0
    assert capsys.readouterr().out == "alpha\nlocal/gamma\noverrides/delta\n"
    assert run(checkout, "list", "--local") == 0
    assert capsys.readouterr().out == "local/gamma\n"
    assert run(checkout, "list", "--templates") == 0
    assert capsys.readouterr().out == "powershell-core\npowershell-full\n"


def test_usage_errors(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "nope") == 2
    assert "unknown command: nope" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exit_info:
        run(checkout, "list", "--bogus")
    assert exit_info.value.code == 2


def test_help(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(checkout, "help") == 0
    text = capsys.readouterr().out
    assert text.startswith("Usage: aur-packages COMMAND")
    # one line per command, by its brief
    assert "  push         Check the packages, then push them to the AUR\n" in text
    assert all(len(line) <= cli.WIDTH for line in text.splitlines())
    assert run(checkout, "push", "--help") == 0
    page = capsys.readouterr().out
    assert page.startswith("Usage: aur-packages push [OPTION...] [PACKAGE...]\n")
    # paths and options aren't broken at their hyphens, paragraphs stay apart
    assert "refs/aur-packages/pushed/PACKAGE" in page
    assert "\n\nRefuses, --dry-run included" in page
    assert "\nOptions:\n  --no-check " in page
    assert run(checkout, "overrides", "--help") == 0
    page = capsys.readouterr().out
    assert page.startswith("Usage: aur-packages overrides check|add|pull|remove\n")
    assert "\n  remove [--force] PACKAGE...  Remove overrides" in page


def test_every_command_has_help(checkout: Checkout, capsys: pytest.CaptureFixture[str]) -> None:
    """--help and -h show the page of every command and subcommand, help's own included."""
    for name, command in cli.TABLE.commands.items():
        if command.hidden:
            continue
        for words in ([name], *([name, sub.name] for sub in command.subcommands)):
            for flag in ("--help", "-h"):
                assert run(checkout, *words, flag) == 0, (words, flag)
                assert capsys.readouterr().out.startswith(f"Usage: aur-packages {' '.join(words)}"), (
                    words,
                    flag,
                )


def test_help_pages_fit() -> None:
    """Every command's page, its subcommands' included, fits the width of the help."""
    for command in cli.TABLE.commands.values():
        pages = [cli.command_help(command)]
        pages += [cli.command_help(sub, f"{command.name} {sub.name}") for sub in command.subcommands]
        for page in pages:
            assert all(len(line) <= cli.WIDTH for line in page.splitlines()), command.name


def test_every_command_documented() -> None:
    grouped = [name for _, names in cli.GROUPS for name in names]
    visible = [name for name, command in cli.TABLE.commands.items() if not command.hidden]
    # every command that isn't hidden is in exactly one group of the overview
    assert sorted(grouped) == sorted(visible)
    for command in cli.TABLE.commands.values():
        assert command.help, command.name
        for sub in (command, *command.subcommands):
            # the briefs show in the overview and the completions, which cut at 60 characters
            assert sub.hidden or 0 < len(sub.brief) <= 60, sub.name
        for option in command.options:
            assert option.help, (command.name, option.names)


def candidates(checkout: Checkout, *words: str) -> list[str]:
    return [line.split("\t", 1)[0] for line in complete(checkout, list(words))]


def test_complete_commands(checkout: Checkout) -> None:
    assert "push" in candidates(checkout, "")
    assert candidates(checkout, "pu") == ["pull", "push", "publish"]
    assert "pins" in candidates(checkout, "p")
    assert candidates(checkout, "nope", "") == []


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
        "local/gamma",
        "overrides/delta",
    ]
    assert candidates(checkout, "publish", "") == ["local/gamma"]
    assert candidates(checkout, "overrides", "") == ["check", "add", "pull", "remove"]
    assert candidates(checkout, "overrides", "pull", "") == ["overrides/delta"]
    assert candidates(checkout, "completion", "") == ["bash", "zsh", "fish", "pwsh"]
    assert candidates(checkout, "completion", "bash", "") == []
    assert candidates(checkout, "sysupgrade", "--", "") == []
    assert candidates(checkout, "commit-msg", "") == [":files"]


def test_command_names_are_unique() -> None:
    # A second command of a name would replace the first in the table unnoticed: refused
    table = cli.Table()
    table.add(cli.Command("x", "", "X"))
    with pytest.raises(ValueError, match="two commands are called x"):
        table.add(cli.Command("x", "", "Another X"))
