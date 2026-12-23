"""The completions of the shells: what the word being typed can become, from the command table.

The scripts of completions/ only pass the command line to pkgkiln __complete (pkgkiln-dev __complete), which prints a
candidate per line, with a tab and its description where there is one, or :files or :dirs for the
shell to complete paths itself.
"""

from collections.abc import Sequence

from pkgkiln import cli
from pkgkiln.cli import TABLE, Command, Completer, Option
from pkgkiln.repo import AUR, LOCAL, OVERRIDES, Checkout, kind, package_name


def find_option(command: Command, word: str) -> Option | None:
    name = word.split("=", 1)[0]
    for option in command.options:
        if name in option.names:
            return option
    return None


def repo_packages() -> list[str]:
    """The packages of the system's aurutils repository, none without one."""
    from pkgkiln.build import SystemRepo
    from pkgkiln.unneeded import read_database

    try:
        return sorted(read_database(SystemRepo.find().db))
    except Exception:  # noqa: BLE001 (no aurutils, no repository: nothing to complete)
        return []


def values(checkout: Checkout, completer: Completer) -> list[str]:
    """The candidates of a kind of argument, without descriptions."""
    if isinstance(completer, tuple):
        return list(completer)
    packages = checkout.package_dirs()
    match completer:
        case "packages":
            return packages
        case "aur-packages":
            return [d for d in packages if kind(d) == AUR]
        case "local-packages":
            return [d for d in packages if kind(d) == LOCAL]
        case "overrides":
            return [d for d in packages if kind(d) == OVERRIDES]
        case "buildables":
            return [*checkout.groups(), *packages]
        case "sections":
            return list(checkout.config().sections)
        case "repo-packages":
            return repo_packages()
        case "signer-actions":
            return ["list", "add", "remove", "export"]
        case "files":
            return [":files"]
        case "dirs":
            return [":dirs"]
        case "commands":
            return [c.name for c in visible(cli.TOOL)]
    return []


def offered(checkout: Checkout, completer: Completer, typed: str) -> list[str]:
    """The candidates for what's typed: packages by their name, which every command takes, and by
    their folder once a folder is being typed."""
    candidates = values(checkout, completer)
    if completer not in ("packages", "aur-packages", "local-packages", "overrides", "buildables"):
        return candidates
    names = [package_name(candidate) for candidate in candidates]
    by_name = "/" not in typed and any(name.startswith(typed) for name in names)
    return names if by_name else candidates


def visible(tool: str) -> list[Command]:
    """The commands of a program that its help lists."""
    names = cli.commands_of(tool)
    return [c for c in TABLE.commands.values() if c.name in names and not c.hidden]


def matching(candidates: Sequence[str], current: str, prefix: str = "") -> list[str]:
    """The candidates that start with the word typed, or the shell's own path completion."""
    if candidates and candidates[0] in (":files", ":dirs"):
        return [candidates[0]]
    return [prefix + c for c in candidates if (prefix + c.split("\t", 1)[0]).startswith(current)]


def complete(checkout: Checkout, words: Sequence[str]) -> list[str]:
    """The candidates for the last of the words, the command line after the program's name.

    bash passes an option's value after = as words of their own (--target, =, aarch64), the other
    shells as one word (--target=aarch64).
    """
    # pkgkiln dev COMMAND: pkgkiln-dev's commands
    if cli.TOOL == cli.USER and len(words) > 1 and words[0] == "dev":
        cli.TOOL = cli.DEV
        words = words[1:]
    names = cli.commands_of(cli.TOOL)
    *before, current = words or [""]
    if len(before) >= 2 and before[-1] == "=":
        before, value_of = before[:-2], before[-2]
    else:
        value_of = None
    command: Command | None = None
    sub: Command | None = None
    expect: Option | None = None
    used: set[Option] = set()
    positionals = 0
    ended = False
    for word in before:
        if expect is not None:
            expect = None
            continue
        if ended:
            positionals += 1
            continue
        if word == "--":
            ended = True
            continue
        target = sub or command
        if word.startswith("-") and target is not None:
            option = find_option(target, word)
            if option is not None:
                used.add(option)
                if option.value is not None and "=" not in word:
                    expect = option
            continue
        if command is None:
            command = TABLE.get(word) if word in names else None
            if command is None:
                return []
            continue
        if command.subcommands and sub is None:
            sub = next((s for s in command.subcommands if s.name == word), None)
            if sub is None:
                return []
            continue
        positionals += 1

    if command is None:
        candidates = [f"{c.name}\t{c.summary()}" for c in visible(cli.TOOL)]
        if cli.TOOL == cli.USER:
            candidates.append("dev\tRun a command of pkgkiln-dev, for the maintainers of a registry")
        return matching(candidates, current)
    target = sub or command
    if value_of is not None:
        option = find_option(target, value_of)
        return (
            matching(offered(checkout, option.complete, current), current) if option and option.value else []
        )
    if expect is not None:
        return matching(offered(checkout, expect.complete, current), current)
    if current.startswith("-") and "=" in current:
        option = find_option(target, current)
        if option is None or option.value is None:
            return []
        name, typed = current.split("=", 1)
        return matching(offered(checkout, option.complete, typed), current, f"{name}=")
    if current.startswith("-") and not ended:
        candidates = [
            f"{name}\t{o.help}"
            for o in target.options
            if not o.hidden and (o.repeat or o not in used)
            for name in o.names
        ]
        return matching(candidates, current)
    if command.subcommands and sub is None:
        return matching([f"{s.name}\t{s.summary()}" for s in command.subcommands if not s.hidden], current)
    if isinstance(target.arguments, tuple) and positionals:
        return []
    return matching(offered(checkout, target.arguments, current), current)
