"""The commands of aur-packages: one table, from which the help, the parsing and the completions come."""

import argparse
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from aur_packages import (
    aur,
    aurstatus,
    aurweb,
    build,
    checks,
    hooks,
    keys,
    local,
    lookup,
    overrides,
    pins,
    reinstall,
    repos,
    search,
    sync,
    tray,
    unneeded,
    updates,
    upstream,
)
from aur_packages.repo import Checkout, SelectionError
from aur_packages.tools import MissingTools

# What the arguments or an option's value complete to: a kind, or the choices
#   packages        all packages (folders, as list prints them)
#   aur-packages    the packages at the top level
#   local-packages  the packages of local/
#   overrides       the packages of overrides/
#   buildables      the packages and the build groups of pkgkiln.toml
#   sections        the README's sections of pkgkiln.toml
#   repo-packages   the packages of the system's aurutils repository
#   files, dirs     paths
Completer = str | tuple[str, ...] | None

Runner = Callable[[Checkout, argparse.Namespace], int]

WIDTH = 100


@dataclass(frozen=True)
class Option:
    """An option: its spellings, and the name of its value if it takes one."""

    names: tuple[str, ...]
    help: str
    value: str | None = None
    complete: Completer = None
    repeat: bool = False
    # Spellings still accepted, e.g. by the hooks of the packages, but neither documented nor completed
    aliases: tuple[str, ...] = ()

    def dest(self) -> str:
        """The attribute of the parsed arguments: the first long spelling's name."""
        long = next((name for name in self.names if name.startswith("--")), self.names[0])
        return long.lstrip("-").replace("-", "_")


@dataclass(frozen=True)
class Command:
    """A command or a subcommand, with its synopsis (after the name) and its help."""

    name: str
    synopsis: str
    help: str
    options: tuple[Option, ...] = ()
    arguments: Completer = None
    subcommands: tuple[Command, ...] = ()
    hidden: bool = False
    run: Runner | None = None
    # Arguments after -- belong to another program (sysupgrade's aur sync)
    passthrough: bool = False
    # The subcommand without one given (overrides: check)
    default: str | None = None
    # A short summary for the overview of the help and the completions, at most 60 characters
    brief: str = ""

    def summary(self) -> str:
        """The brief, or without one the first sentence of the help, shortened at a word."""
        return self.brief or textwrap.shorten(self.help.split(". ")[0].rstrip("."), 60, placeholder="…")


@dataclass
class Table:
    """The commands by name, in the order of the help."""

    commands: dict[str, Command] = field(default_factory=dict)

    def add(self, command: Command) -> None:
        """Add a command; a second one of the same name would replace the first unnoticed."""
        if command.name in self.commands:
            raise ValueError(f"two commands are called {command.name}")
        self.commands[command.name] = command

    def get(self, name: str) -> Command | None:
        return self.commands.get(name)


def run_list(checkout: Checkout, args: argparse.Namespace) -> int:
    if args.templates:
        names = list(checkout.config().groups)
    elif args.local:
        names = [d for d in checkout.package_dirs() if d.startswith("local/")]
    else:
        names = checkout.package_dirs()
    for name in names:
        print(name)
    return 0


COMPLETION_FILES = {
    "bash": "aur-packages.bash",
    "zsh": "_aur-packages",
    "fish": "aur-packages.fish",
    "pwsh": "aur-packages.ps1",
}


def manpage_command(name: str, folder: Path | None = None) -> int:
    """Run a command of the man pages; their module imports this one, so it's imported here."""
    from aur_packages import manpage

    run: Callable[[Path | None], int] = getattr(manpage, name)
    return run(folder)


def run_completion(checkout: Checkout, args: argparse.Namespace) -> int:
    sys.stdout.write((checkout.root / "completions" / COMPLETION_FILES[args.choice]).read_text())
    return 0


def with_arguments(args: argparse.Namespace, least: int, most: int, run: Callable[[list[str]], int]) -> int:
    """Run a command with a number of positional arguments, or fail with a usage error."""
    given: list[str] = args.arguments
    if not least <= len(given) <= most:
        expected = f"{least} argument" if least == most == 1 else f"{least} to {most} arguments"
        print(f"aur-packages: expected {expected}, got {len(given)}", file=sys.stderr)
        return 2
    return run(given)


def signing(args: argparse.Namespace) -> bool | None:
    """--sign or --no-sign, the later one winning; None without either."""
    if args.sign and args.no_sign:
        print("aur-packages: --sign and --no-sign contradict each other", file=sys.stderr)
        raise SystemExit(2)
    return True if args.sign else False if args.no_sign else None


def system_repo(args: argparse.Namespace) -> bool | None:
    """--system-repo or --no-system-repo; None without either, for the default."""
    if args.system_repo and args.no_system_repo:
        print("aur-packages: --system-repo and --no-system-repo contradict each other", file=sys.stderr)
        raise SystemExit(2)
    return True if args.system_repo else False if args.no_system_repo else None


def run_build(checkout: Checkout, args: argparse.Namespace) -> int:
    if args.chroot and args.local:
        print("aur-packages: --chroot and --local contradict each other", file=sys.stderr)
        return 2
    settings = build.Build(
        method="local" if args.local else "chroot",
        install=args.install,
        dry_run=args.dry_run,
        keep=args.keep,
        add=args.add,
        signing=signing(args),
        remove=args.remove,
        dotnet_bin=args.dotnet_bin,
        nuget_bin=args.nuget_bin,
        testing=args.testing,
        sanitise=args.sanitize or "",
        target=args.target or "",
        reuse=args.repo or "",
        fetch_keys=args.auto_key_retrieve,
        system_repo=system_repo(args),
        dependants=args.dependants,
    )
    return build.run_build(checkout, args.arguments, settings)


SANITISERS = ("undefined", "address", "address,undefined")
TARGETS = tuple(build.TARGETS)

DRY_RUN = Option(("-n", "--dry-run"), "only show what would be done")

TABLE = Table()
for _command in (
    Command(
        "pull",
        "",
        "Pull the packages from the AUR (git subtree pull, as aurpublish --pull did)",
        brief="Pull the packages from the AUR",
        options=(DRY_RUN,),
        arguments="aur-packages",
        run=lambda checkout, args: aur.run_pull(checkout, args.arguments, args.dry_run),
    ),
    Command(
        "push",
        "",
        "Check, then push the packages to the AUR (their git subtree split, over SSH), or with --no-check without the "
        "checks, e.g. while a linter isn't installed.\n\n"
        "Leaves out packages without commits since their last push "
        "(refs/aur-packages/pushed/PACKAGE), which --force pushes anyway; --exclude PACKAGE leaves "
        "a package out (repeatable), e.g. one whose AUR request is still pending. A pushed package "
        "leaves the tray's list of outdated packages once its version is at least the new one.\n\n"
        "Refuses, --dry-run included, a package whose history for the AUR has a commit without a "
        "PKGBUILD or .SRCINFO, which the AUR would refuse: e.g. after a merge with a side without "
        "the package, which needs a join commit.",
        brief="Check the packages, then push them to the AUR",
        options=(
            Option(("--no-check",), "push without running the checks", aliases=("--nocheck",)),
            Option(("--force",), "also push packages without commits since their last push"),
            Option(("--exclude",), "leave a package out", "PACKAGE", "aur-packages", repeat=True),
            DRY_RUN,
        ),
        arguments="aur-packages",
        run=lambda checkout, args: aur.run_push(
            checkout, args.arguments, args.exclude or [], args.no_check, args.force, args.dry_run
        ),
    ),
    Command(
        "adopt",
        "PACKAGE...",
        "Merge the history the AUR has of packages into their subtrees, keeping their files, so that "
        "push can push on top of it: for a package that was on the AUR before, deleted or taken over "
        "from another maintainer (the AUR only accepts pushes on top of its history)",
        brief="Merge the AUR's history of packages, to push on top of it",
        options=(DRY_RUN,),
        arguments="aur-packages",
        run=lambda checkout, args: aur.run_adopt(checkout, args.arguments, args.dry_run),
    ),
    Command(
        "publish",
        "[--section SECTION] PACKAGE...",
        "Move packages of local/ to the top level, to push them to the AUR, with their row of "
        "README.md into the table of SECTION (default: Other).\n\n"
        "The history push pushes is the package's earlier history at the top level (if it was "
        "there before, the AUR's included), followed by its commits in local/. Commits the move "
        "(with the checks of the hooks) and the history; doesn't push.\n\n"
        "Refuses a package the AUR has another history of, unless --adopt merges it, as adopt "
        "does, once the package is ours on the AUR.",
        brief="Move packages of local/ to the top level, to publish them",
        options=(
            Option(("--section",), "the table of README.md", "SECTION", "sections"),
            Option(("--adopt",), "merge the AUR's history of a package that's ours there now"),
            DRY_RUN,
        ),
        arguments="local-packages",
        run=lambda checkout, args: aur.run_publish(
            checkout, args.arguments, args.section or "Other", args.adopt, args.dry_run
        ),
    ),
    Command(
        "updates",
        "",
        "Show which packages have a newer upstream version, with the .nvchecker.toml of each, "
        "without changing anything: the results of pkgctl version check (its rules for the files, "
        "its exit statuses), from one nvchecker run that checks them in parallel.\n\n"
        "--state writes the result to ~/.local/state/aur-packages/updates.json for the tray icon "
        "instead (see tray), keeping the entries of packages that weren't checked or whose check "
        "failed; --state --retry also checks the packages that hit GitHub's rate limit again once "
        "it resets (systemd-run).",
        brief="Show the packages with a newer upstream version",
        options=(
            Option(("--state",), "write the result for the tray icon"),
            Option(("--retry",), "check rate-limited packages again once the limit resets"),
        ),
        arguments="packages",
        run=lambda checkout, args: updates.run_updates(checkout, args.arguments, args.state, args.retry),
    ),
    Command(
        "upgrade",
        "",
        "Upgrade the outdated packages to their latest upstream version: the update check finds "
        "them (see updates), and each gets the new pkgver and pkgrel 1, or 0.1 where its pkgrel "
        "has a fraction (local/, overrides/), as pkgctl version upgrade would.\n\n"
        "Its pins then move to the new version (see pins --update), its checksums are taken, the "
        "PKGBUILD formatted and .SRCINFO regenerated. Fails if a pin couldn't be moved.\n\n"
        "Then shows the upstream references of the upgraded packages against their new versions "
        "(see upstream), e.g. backports they contain now.",
        brief="Upgrade outdated packages to their latest upstream version",
        arguments="packages",
        run=lambda checkout, args: pins.run_upgrade(checkout, args.arguments),
    ),
    Command(
        "check",
        "",
        "Run the checks of .pre-commit-config.yaml with prek or pre-commit, or with --manual also "
        "the ones that only run on request (termux-language-server).\n\n"
        "Packages given, only theirs: the hooks of their own .pre-commit-config.yaml, and those of "
        "the top level that check single packages (templates, gitignore, keys, quoting, "
        "environment, pins, pkgrel, upstream, maintainers; for overrides/ only templates, "
        "gitignore and keys).",
        brief="Run the checks of the git hooks",
        options=(Option(("--manual",), "also run the checks that only run on request"),),
        arguments="packages",
        run=lambda checkout, args: checks.run_check(checkout, args.arguments, args.manual),
    ),
    Command(
        "keys",
        "",
        "Check that each package ships the PGP keys of its validpgpkeys, as "
        "keys/pgp/<fingerprint>.asc like Arch Linux's packaging, and only those (run by the keys "
        "hook), so that its sources can be verified without a keyserver. --fetch adds the missing "
        "ones from a keyserver, through a temporary keyring.\n\n"
        "build and sysupgrade import the shipped keys before building, and stop with the missing "
        "ones (-K fetches them).",
        brief="Check the PGP keys the packages ship, or fetch them",
        options=(Option(("--fetch",), "add the missing keys from a keyserver"),),
        arguments="packages",
        run=lambda checkout, args: keys.run_keys(checkout, args.arguments, args.fetch),
    ),
    Command(
        "upstream",
        "",
        "Show the upstream issues, pull requests and commits on GitHub the comments of the "
        "PKGBUILDs refer to (https://github.com/…/pull/1, owner/repo#1, #1 of the package's own "
        "repository, owner/repo@commit), with their state.\n\n"
        "For a merged pull request or a commit, whether the upstream version the package builds "
        "contains it (its source of that repository at its tag or commit, or a git submodule of "
        "its own), else which release does; with the verb of their '# upstream:' directive, and "
        "what the directives want done: a backport that can go, say.\n\n"
        "--check checks the directives, offline (run by the upstream hook): every patch a PKGBUILD "
        "applies has one in the comment right above it.",
        brief="Show the upstream references of the PKGBUILDs",
        options=(Option(("--check",), "check the directives of the patches, offline"),),
        arguments="packages",
        run=lambda checkout, args: upstream.run_upstream(checkout, args.arguments, args.check),
    ),
    Command(
        "commits",
        "",
        "pins --online, its earlier name",
        options=(Option(("--update",), "rewrite the stale pins"),),
        arguments="packages",
        hidden=True,
        run=lambda checkout, args: pins.run_online(checkout, args.arguments, args.update),
    ),
    Command(
        "build",
        "",
        "Build packages or a build group of pkgkiln.toml (e.g. powershell-full) and their dependencies "
        "from this repository in order, in a clean chroot into a private throwaway repo (default), "
        "or --local with makepkg -fCd (--install installs each result). --dry-run prints the plan, "
        "--keep keeps the chroot repo, and --repo DIR continues in the repo of an earlier --keep, "
        "skipping the packages already built there. --dependants also builds everything of this "
        "repository that depends on them, to run or to build, directly or through others, e.g. after "
        "an upgrade of a library, as its users would get them.\n\n"
        "In a chroot, --dotnet-bin builds with Microsoft's .NET (the -bin selector, e.g. "
        "dotnet-build-deps-10.0-bin, with the SDK of the current .NET built by aur sync), and "
        "--nuget-bin with the libraries from nuget.org (powershell-build-deps-bin) instead of the "
        "source-built ones. A .NET Arch Linux doesn't have, e.g. a prerelease, is always "
        "Microsoft's.\n\n"
        "--target aarch64 also cross-builds the architecture-specific packages for aarch64 against "
        "an Arch Linux ARM root, if their PKGBUILDs build for it ($CARCH, $ROOTFS_DIR); --target "
        "aarch64-native builds everything in that root under QEMU (qemu-user-static-binfmt), with "
        "Microsoft's .NET; --target i686 builds the packages for i686 in an Arch Linux 32 root, "
        "natively, without .NET.\n\n"
        "Packages that depend on lib32-* packages build in a multilib chroot (multilib-devel). "
        "--testing builds against Arch Linux's testing repositories (devtools' extra-testing and "
        "multilib-testing), in chroots of their own. --sanitize "
        "undefined|address|address,undefined makes test builds with the sanitisers (their "
        "-fsanitize flags in the chroots' makepkg.conf) and keeps their repo; check() runs on them "
        "too. The chroots are in /var/lib/aur-packages-chroot ($AUR_BUILD_CHROOT), next to the "
        "Arch Linux ARM root (aarch64) and the Arch Linux 32 root (i686), not in aurutils' "
        "/var/lib/aurbuild.\n\n"
        "--add adds the packages, their -debug packages and the AUR dependencies built to the "
        "system's aurutils repository (aur repo) once all have been built, built against the "
        "testing repositories if the system uses them; run it as the repository's owner, e.g. the "
        "aurutils user. Dependencies the repository has in their current version come from there "
        "(--system-repo, the default with --add); --no-system-repo builds them all again, and the "
        "new files replace the old ones.\n\n"
        "The packages added are signed ($GPGKEY, else gpg's default key, as aur build) if the "
        "database is or makepkg signs (sign in BUILDENV), or as --sign or --no-sign say. -R "
        "deletes the files of the versions they replace (repo-add -R, as aur build -R).",
        brief="Build packages and their dependencies in clean chroots",
        options=(
            Option(("--chroot",), "build in a clean chroot (default)"),
            Option(("--local",), "build with makepkg -fCd"),
            Option(("--install",), "install each result of a local build"),
            Option(("-n", "--dry-run"), "print the plan"),
            Option(("--dependants",), "also build what depends on them"),
            Option(("--keep",), "keep the chroot repo"),
            Option(("--add",), "add the packages to the system's aurutils repository"),
            Option(("--sign",), "sign the packages --add adds"),
            Option(("--no-sign",), "don't sign the packages --add adds"),
            Option(("-R", "--remove"), "delete the files of the versions --add replaces (repo-add -R)"),
            Option(("--dotnet-bin",), "build with Microsoft's .NET"),
            Option(
                ("--nuget-bin",),
                "build with the libraries from nuget.org (powershell-build-deps-bin)",
                aliases=("--libs-bin",),
            ),
            Option(("--testing",), "build against Arch Linux's testing repositories"),
            Option(
                ("--sanitize",),
                "make test builds with the sanitisers: undefined, address or address,undefined",
                "SANITISERS",
                SANITISERS,
            ),
            Option(
                ("--target",), "build for aarch64, aarch64-native (under QEMU) or i686", "TARGET", TARGETS
            ),
            Option(("--repo",), "continue in the repo of an earlier --keep", "DIR", "dirs"),
            Option(("-K", "--auto-key-retrieve"), "fetch the PGP keys the packages need, like aur sync -K"),
            Option(
                ("--system-repo",),
                "take dependencies from the system's aurutils repository (default with --add)",
            ),
            Option(
                ("--no-system-repo",),
                "build every dependency again, also those the system's repository has",
            ),
        ),
        arguments="buildables",
        run=lambda checkout, args: run_build(checkout, args),
    ),
    Command(
        "sysupgrade",
        "[OPTION...] [-- AUR_SYNC_OPTION...]",
        "aur sync -u with our packages first: the packages of the top level, local/ and overrides/ "
        "in the aurutils repository with a newer version here, and those of overrides/ and local/ "
        "newer than the installed package they replace (Arch Linux's, the AUR's), are built and "
        "added (build --add). Then aur sync -u updates the rest, with the options after --, "
        "leaving all of ours out.\n\n"
        "Both sign as build --add does. With -R they delete the files of the versions they replace "
        "(repo-add -R, aur sync -R), and then every package file the database doesn't list, older "
        "than it.\n\n"
        "With --rebuild-all, as aur sync --rebuild-all, all packages of the repository are built "
        "again: all of ours it has, then the rest, each pkgbase with an aur sync --rebuild of its "
        "own, after those it depends on, leaving ours out. One that fails doesn't stop the others: "
        "they are listed at the end, and the same command tries them again, leaving out those "
        "rebuilt, which it keeps in rebuild-all-REPO of ~/.cache/aur-packages/builds until a run "
        "rebuilds them all; --ignore after -- leaves a package out, and those the repository has in a "
        "newer version than the AUR's, built from a changed PKGBUILD, are left out, which a rebuild "
        "would downgrade (except VCS packages). After a failure, it waits for the "
        "AUR while it doesn't answer (an outage of the network), then tries again. Ours take their dependencies "
        "from the repository only with --system-repo then, as its files may be what is broken.",
        brief="Update the aurutils repository, our packages first",
        options=(
            Option(("-S", "--sign"), "sign the packages added"),
            Option(("--no-sign",), "don't sign the packages added"),
            Option(
                ("-R", "--remove"),
                "delete the files of the versions replaced (repo-add -R, aur sync -R), and those the "
                "database doesn't list",
            ),
            Option(("-K", "--auto-key-retrieve"), "fetch the PGP keys the packages need, like aur sync -K"),
            Option(
                ("--rebuild-all",),
                "build every package of the repository again, ours first, then each of the AUR's on its own",
            ),
            Option(("--system-repo",), "take dependencies from the system's aurutils repository"),
            Option(("--no-system-repo",), "build every dependency from this repository"),
            Option(("--repo",), "continue in the repo of a failed sysupgrade", "DIR", "dirs"),
        ),
        passthrough=True,
        run=lambda checkout, args: build.run_sysupgrade(
            checkout,
            signing(args),
            args.passthrough,
            build.Build(
                fetch_keys=args.auto_key_retrieve, reuse=args.repo or "", system_repo=system_repo(args)
            ),
            args.remove,
            args.rebuild_all,
        ),
    ),
    Command(
        "unneeded",
        "[--remove]",
        "The packages of the system's aurutils repository that nothing needs any more: neither "
        "installed, nor a dependency of a needed package, to run or to build (depends, makedepends, "
        "checkdepends, by name or by what it provides), nor of the pkgbase of a needed package: a "
        "split package's others and its debug package, which every build of it adds again. E.g. the "
        "dependencies of an uninstalled package, with their debug packages. An installed debug "
        "package (makepkg's, not one only called like one, e.g. java-debug) keeps only itself.\n\n"
        "With --remove, they're removed from the repository (pkgkiln's writer, repo-add's lock), signed "
        "like the database, with their files.",
        brief="Find the packages of the aurutils repository nothing needs",
        options=(Option(("--remove",), "remove them from the repository, with their files"),),
        run=lambda checkout, args: unneeded.run_unneeded(args.remove),
    ),
    Command(
        "repo",
        "list|explicit|asdeps|autoremove|publish|use|clean",
        "The explicit packages of the system's aurutils repository, like pacman's install reasons: a "
        "package is explicit when asked for, else only needed by others, and autoremove takes out "
        "what no explicit package needs, to run or to build, as unneeded does from the installed "
        "packages. The explicit packages are the repository owner's, in "
        "$XDG_STATE_HOME/pkgkiln/repos/<repository>/state.json, outside the repository's folder.\n\n"
        "Run it as the repository's owner. Start with repo explicit --from-installed, which marks "
        "the packages installed on this host; autoremove refuses a repository without explicit "
        "packages, of which it would take out everything.",
        brief="The explicit packages of the aurutils repository",
        subcommands=(
            Command(
                "list",
                "[--explicit|--unneeded]",
                "The packages with their reasons: explicit, dependency (needed by an explicit one), "
                "or unneeded (what autoremove takes out)",
                brief="List the packages with their reasons",
                options=(
                    Option(("--explicit",), "only the explicit ones"),
                    Option(("--unneeded",), "only those autoremove takes out"),
                ),
                run=lambda c, a: repos.run_list(a.explicit, a.unneeded),
            ),
            Command(
                "explicit",
                "[--from-installed] [PACKAGE...]",
                "Mark packages as explicit (pacman -D --asexplicit); --from-installed marks those "
                "installed on this host",
                brief="Mark packages as explicit",
                options=(Option(("--from-installed",), "the packages installed on this host"),),
                arguments="repo-packages",
                run=lambda c, a: repos.run_mark(a.arguments, True, a.from_installed),
            ),
            Command(
                "asdeps",
                "PACKAGE...",
                "Mark packages as only needed by others (pacman -D --asdeps): autoremove takes them "
                "out once nothing explicit needs them",
                brief="Mark packages as needed by others only",
                arguments="repo-packages",
                run=lambda c, a: repos.run_mark(a.arguments, False),
            ),
            Command(
                "autoremove",
                "[-n]",
                "Take out the packages no explicit package needs, with their files (repo-add's lock), "
                "signed like the database; -n lists them only",
                brief="Remove the packages nothing explicit needs",
                options=(DRY_RUN,),
                run=lambda c, a: repos.run_autoremove(a.dry_run),
            ),
            Command(
                "publish",
                "--url URL [--grace HOURS] [--web nginx|caddy [--install]]",
                "Serve the repository to other machines at URL: records it, writes the public key of "
                "its signing key (REPO.asc) and the pacman.conf section of its clients (REPO.conf) "
                "next to its database, and from then on keeps the files of removed or replaced "
                "packages for the grace period (default 24 hours), which repo clean honours, as "
                "clients use the database they synced last. --web prints a snippet of that web "
                "server's configuration for the folder, --install writes it to its snippets folder "
                "as root, for its configuration to include; neither changes the configuration itself.",
                brief="Serve the repository to other machines",
                options=(
                    Option(("--url",), "the URL the repository is served at", "URL"),
                    Option(("--grace",), "hours before unlisted files go", "HOURS"),
                    Option(("--web",), "the web server of the snippet", "SERVER", ("nginx", "caddy")),
                    Option(("--install",), "write the snippet as root instead of printing it"),
                ),
                run=lambda c, a: repos.run_publish(
                    a.url or "", float(a.grace) if a.grace else None, a.web, a.install
                ),
            ),
            Command(
                "use",
                "--name NAME --url URL --fingerprint FINGERPRINT [-n]",
                "Use a repository served elsewhere on this host: fetches its key (URL/NAME.asc), "
                "checks it against the full fingerprint given out of band, adds it to pacman's keyring "
                "and signs it locally, and writes its section (SigLevel = Required) to "
                "/etc/pacman.d/pkgkiln-NAME.conf, as root, for an Include line in pacman.conf. -n "
                "checks the key and shows what it would do. Run it as the user that installs packages.",
                brief="Use a served repository on this host",
                options=(
                    Option(("--name",), "the repository's name", "NAME"),
                    Option(("--url",), "the URL it is served at", "URL"),
                    Option(("--fingerprint",), "its signing key's full fingerprint", "FINGERPRINT"),
                    DRY_RUN,
                ),
                run=lambda c, a: repos.run_use(a.name or "", a.url or "", a.fingerprint or "", a.dry_run),
            ),
            Command(
                "clean",
                "",
                "Delete the package files and signatures of the repository's folder that its database "
                "doesn't list, older than the database (as sysupgrade -R does after its builds)",
                brief="Delete the files the database doesn't list",
                run=lambda c, a: repos.run_clean(),
            ),
        ),
    ),
    Command(
        "search",
        "[--by FIELD] TERM...",
        "Search everywhere a package can come from, in one list: Arch Linux's repositories as "
        "pacman.conf lists them (through pyalpm, as pacman -Ss), our local repositories apart; this "
        "checkout's packages; and the AUR. Each result says where it's from and its version, whether "
        "it's installed and whether the aurutils repository has it; a package of ours that the AUR "
        "has as well, with the AUR's version and status, and an AUR package that Arch has as well, "
        "with where. Terms are regular expressions, all of which have to match the name or the "
        "description; --by searches the AUR by another field (maintainer, depends, provides, …) "
        "only.",
        brief="Search Arch's repositories, ours and the AUR",
        options=(Option(("--by",), "the AUR's field to search by", "FIELD", aurweb.SEARCH_FIELDS),),
        arguments="packages",
        run=lambda c, a: search.run_search(c, a.arguments, a.by),
    ),
    Command(
        "info",
        "PACKAGE...",
        "Show packages from the registry they resolve to: this checkout first, then the AUR "
        "(docs/design/library.md), with their versions, dependencies and, for the AUR's, maintainer "
        "and votes; and the package of the same name a registry before it shadows.",
        brief="Show packages from the registries",
        arguments="packages",
        run=lambda c, a: lookup.run_info(c, a.arguments),
    ),
    Command(
        "depends",
        "[--reverse|--graph] PACKAGE...",
        "The plan to build packages: their pkgbases and those of what they need, to run or to build, "
        "in build order, each with its registry, then (on stderr) what the system's sync "
        "repositories satisfy, through pyalpm, our local repositories apart, and what nothing "
        "satisfies. --graph prints the graph as DOT; --reverse the packages of this checkout that "
        "need them.",
        brief="Show what building packages needs, in order",
        options=(
            Option(("--reverse",), "the packages of this checkout that need them"),
            Option(("--graph",), "the graph, as DOT"),
        ),
        arguments="packages",
        run=lambda c, a: lookup.run_depends(c, a.arguments, a.graph, a.reverse),
    ),
    Command(
        "fetch",
        "PACKAGE...",
        "Fetch the AUR's git repositories of packages into $XDG_DATA_HOME/pkgkiln/aur/<pkgbase>, "
        "where they stay for the diffs of a review: cloned, or fetched (not merged) if there; with "
        "AUR_FETCH_USE_MIRROR=1 from the AUR's mirror on GitHub, as aur fetch. A package of this "
        "checkout is where it is, which it prints.",
        brief="Fetch the AUR's repositories of packages",
        arguments="packages",
        run=lambda c, a: lookup.run_fetch(c, a.arguments),
    ),
    Command(
        "sync",
        "[OPTION...] [PACKAGE...]",
        "Upgrade the system's aurutils repository from the registries in one run "
        "(docs/design/library.md): the packages of the repository, or those named (which become "
        "explicit), that a registry has in a newer version, ours and the AUR's alike, the VCS "
        "packages whose remote has moved on, and what they need that the repository lacks, in build "
        "order. The AUR's are fetched and reviewed first, all of them before anything is built, "
        "each a decision (approve, skip, by commit, quit), showing only what changed since the "
        "reviewed commit; one skipped is left out with what needs it. Then the approved commits are "
        "built in clean chroots and added, and the reviews and VCS revisions recorded in the "
        "repository's state.\n\n"
        "Without a terminal, what isn't reviewed at its current commit is left out. -n shows the "
        "plan only; --no-review approves without asking, for a run you vouch for; --vcs-record "
        "records the remotes' revisions of the VCS packages without building, for a repository whose "
        "VCS packages are current. --upgrade first upgrades our packages the repository has to newer "
        "upstream releases (nvchecker, as upgrade does) in a worktree of this checkout and builds "
        "them from there, keeping each change as a patch in the repository's state folder "
        "($XDG_STATE_HOME/pkgkiln/repos/REPO/patches) to apply in your checkout and commit; nothing "
        "is committed or pushed. Run it as the repository's owner.",
        brief="Upgrade the aurutils repository from the registries",
        options=(
            DRY_RUN,
            Option(("--no-review",), "approve without asking"),
            Option(("--vcs-record",), "record the VCS packages' remote revisions, build nothing"),
            Option(("--upgrade",), "upgrade ours to newer upstream releases first (nvchecker)"),
            Option(("-S", "--sign"), "sign the packages added"),
            Option(("--no-sign",), "don't sign the packages added"),
            Option(("-R", "--remove"), "delete the files of the versions replaced"),
            Option(("-K", "--auto-key-retrieve"), "fetch missing PGP keys from a keyserver"),
        ),
        arguments="packages",
        run=lambda c, a: sync.run_sync(
            c,
            a.arguments,
            build.Build(
                dry_run=a.dry_run,
                signing=signing(a),
                remove=a.remove,
                fetch_keys=a.auto_key_retrieve,
            ),
            a.no_review,
            a.vcs_record,
            a.upgrade,
        ),
    ),
    Command(
        "reinstall",
        "[-n]",
        "Reinstall the installed packages that the system's aurutils repository has a newer build "
        "of at the same version, as sysupgrade --rebuild-all and build --dependants --add leave "
        "them: pacman only upgrades to a newer version, and keeps the old builds otherwise. It runs "
        "pacman -Syu with them as targets (as root, like aurutils: $AUR_PACMAN_AUTH, else sudo), "
        "which reinstalls a target at the same version and upgrades the rest with it, so nothing is "
        "left half upgraded.\n\n"
        "Run it as the user that installs packages, not the repository's owner. -n prints the "
        "command instead.",
        brief="Reinstall packages rebuilt at the same version",
        options=(Option(("-n", "--dry-run"), "print the pacman command"),),
        run=lambda checkout, args: reinstall.run_reinstall(args.dry_run),
    ),
    Command(
        "aur-status",
        "",
        "The AUR's packages of the system's aurutils repository that need a look, apart from ours: "
        "orphaned, flagged out of date (since when), not on the AUR any more, or newer in the "
        "repository than on the AUR, built from a changed PKGBUILD, which a rebuild from the AUR "
        "would downgrade (not VCS packages, whose pkgver() makes theirs newer as a rule). One "
        "request to the AUR for all of them.\n\n"
        "How long ago a package was last updated isn't one of them: many just had no release since. "
        "One that is orphaned or out of date can be adopted, in local/ until the AUR hands it over; "
        "one newer here keeps its changed PKGBUILD in local/.",
        brief="Find the aurutils repository's AUR packages to look at",
        run=lambda checkout, args: aurstatus.run_aur_status(checkout),
    ),
    Command(
        "sync-templates",
        "",
        "Copy templates/package into the packages and write the configuration at the top level, or "
        "with --dry-run only report the files that differ, and fail then",
        brief="Copy templates/package into the packages",
        options=(Option(("-n", "--dry-run"), "only report the files that differ", aliases=("--check",)),),
        arguments="packages",
        run=lambda checkout, args: checks.run_sync(checkout, args.arguments, args.dry_run),
    ),
    Command(
        "setup",
        "",
        "Install the git hooks that run the checks before each commit, replacing aurpublish's, fill "
        "in the summary of the commit message and check it",
        brief="Install the git hooks",
        run=lambda checkout, args: hooks.run_setup(checkout),
    ),
    Command(
        "tray",
        "install|remove",
        "Install a daily update check of this checkout's packages (the systemd user units of "
        "systemd/, updates --state) and a tray icon (tray run, autostarted) that shows the outdated "
        "packages and announces new versions once; or remove them again",
        brief="Install or remove the daily update check and its tray icon",
        subcommands=(
            Command(
                "install",
                "",
                "Install the update check and the tray icon",
                brief="Install the update check and the tray icon",
                run=lambda c, a: tray.run_install(c),
            ),
            Command(
                "remove",
                "",
                "Remove them",
                brief="Remove the update check and the tray icon",
                run=lambda c, a: tray.run_remove(c),
            ),
            Command(
                "run",
                "",
                "Show the tray icon (needs python-gobject)",
                brief="Show the tray icon",
                run=lambda c, a: tray.run_icon(c),
            ),
        ),
    ),
    Command(
        "commit-msg",
        "FILE",
        "Check a commit message against the convention in CONTRIBUTING.md (run by the commit-msg hook)",
        brief="Check a commit message (the commit-msg hook)",
        arguments="files",
        run=lambda checkout, args: with_arguments(args, 1, 1, lambda f: hooks.run_commit_msg(checkout, f[0])),
    ),
    Command(
        "prepare-commit-msg",
        "FILE [SOURCE]",
        "Fill in the summary of an empty commit message from the staged changes: upgpkg: with the "
        "staged version when they change a package's version, else the scope (run by the "
        "prepare-commit-msg hook)",
        brief="Fill in the summary of a commit message (hook)",
        arguments="files",
        run=lambda checkout, args: with_arguments(
            args, 1, 3, lambda f: hooks.run_prepare_commit_msg(checkout, f[0], f[1] if len(f) > 1 else "")
        ),
    ),
    Command(
        "gitignore",
        "",
        "Check that each package's .gitignore has the patterns of toptal's archlinuxpackages template, "
        "as CONTRIBUTING.md asks, next to its own (run by the gitignore hook)",
        brief="Check the packages' .gitignore against the template",
        arguments="packages",
        run=lambda checkout, args: checks.run_gitignore(checkout, args.arguments),
    ),
    Command(
        "pkgrel",
        "",
        "Check that the packages published to the AUR (the top level) have a whole pkgrel: the .1 of "
        "local/ and overrides/, above what they replace, has no reason there (run by the pkgrel hook)",
        brief="Check that the AUR's packages have a whole pkgrel",
        arguments="packages",
        run=lambda checkout, args: checks.run_pkgrel(checkout, args.arguments),
    ),
    Command(
        "quoting",
        "",
        "Check the quoting of the metadata arrays (depends, optdepends, …) of the PKGBUILDs against "
        "the convention in CONTRIBUTING.md (run by the quoting hook)",
        brief="Check the quoting of the PKGBUILDs' metadata arrays",
        arguments="packages",
        run=lambda checkout, args: checks.run_quoting(checkout, args.arguments),
    ),
    Command(
        "environment",
        "",
        "Check that the PKGBUILDs don't set HOME, GNUPGHOME, TMPDIR, PATH, LD_LIBRARY_PATH, LD_PRELOAD "
        "or XDG_* for makepkg's shell, where they stay for the functions after and makepkg's own steps "
        "like signing: local -x or VAR=value for a command instead (run by the environment hook)",
        brief="Check what the PKGBUILDs set in makepkg's environment",
        arguments="packages",
        run=lambda checkout, args: checks.run_environment(checkout, args.arguments),
    ),
    Command(
        "pins",
        "",
        "Check that the _commit of a version like git describe's (…r83.g4b8b3d3) is the commit it "
        "names, without the network (run by the pins hook).\n\n"
        "--online shows, for each package that pins something, whether its pins are the ones its "
        "version names: the upstream commit its pkgver was published from (the commit a git "
        "describe pkgver names, or the NuGet package's repository commit), or what pins.toml says "
        "(the VMR's commits, branch heads, values in files of a release), flagging stale ones. "
        "--update rewrites them and refreshes the checksums and .SRCINFO.",
        brief="Check the pinned commits, or look up what they should be",
        options=(
            Option(("--online",), "look up what every pin should be"),
            Option(("--update",), "rewrite the stale pins (online)"),
        ),
        arguments="packages",
        run=lambda checkout, args: (
            pins.run_online(checkout, args.arguments, args.update)
            if args.online or args.update
            else pins.run_pins(checkout, args.arguments)
        ),
    ),
    Command(
        "readme",
        "",
        "Check README.md's tables of the packages against the packages: a row for each, with its "
        "link, packages and pkgdesc (run by the readme hook)",
        brief="Check README.md's tables of the packages",
        run=lambda checkout, args: checks.run_readme(checkout),
    ),
    Command(
        "maintainers",
        "",
        "Check the # Maintainer: and # Contributor: lines of the PKGBUILDs: the Maintainer lines "
        "first, addresses obscured as name at domain dot tld, ours among them (run by the "
        "maintainers hook). The commit-msg hook checks that the staged PKGBUILDs list the commit's "
        "author.\n\n"
        "--aur compares the Maintainer lines with the maintainers and co-maintainers on the AUR "
        "(maintainers.toml maps their usernames to names), and says when a package of local/ has "
        "been handed to us there. updates --state does that too, for the tray.",
        brief="Check the Maintainer and Contributor lines",
        options=(
            Option(("--aur",), "compare with the maintainers on the AUR"),
            Option(("--json",), "print the comparison with the AUR as JSON, with --aur"),
        ),
        arguments="packages",
        run=lambda checkout, args: checks.run_maintainers(checkout, args.arguments, args.aur, args.json),
    ),
    Command(
        "overrides",
        "",
        "Compare, add, pull or remove the packages of overrides/",
        brief="Compare, add, pull or remove the packages of overrides/",
        subcommands=(
            Command(
                "check",
                "[PACKAGE...]",
                "Compare the packages of overrides/ with Arch Linux's repositories, and fail if Arch "
                "has caught up with one, which then isn't needed any more. Compares with the version "
                "pacman would install, from the repositories in pacman.conf's order, the testing ones "
                "included",
                arguments="overrides",
                brief="Compare the overrides with Arch Linux's repositories",
                run=lambda checkout, args: overrides.run_check(checkout, args.arguments),
            ),
            Command(
                "add",
                "PACKAGE",
                "Import Arch Linux's packaging of a package as overrides/<pkgbase>, a subtree of it, "
                "and prepare the first commit of the changes: the README.md row, the .gitignore and a "
                "pkgrel below Arch's next release",
                options=(DRY_RUN,),
                arguments="arch-package",
                brief="Import Arch Linux's packaging of a package as an override",
                run=lambda checkout, args: with_arguments(
                    args, 1, 1, lambda given: overrides.run_add(checkout, given[0], args.dry_run)
                ),
            ),
            Command(
                "pull",
                "PACKAGE...",
                "Merge Arch Linux's updates of the overrides' packaging into them",
                options=(DRY_RUN,),
                arguments="overrides",
                brief="Merge Arch Linux's updates into overrides",
                run=lambda checkout, args: overrides.run_pull(checkout, args.arguments, args.dry_run),
            ),
            Command(
                "remove",
                "[--force] PACKAGE...",
                "Remove overrides once Arch Linux has caught up with them (or with --force anyway), "
                "with their README.md rows, and commit",
                options=(Option(("--force",), "remove it even if Arch Linux hasn't caught up"), DRY_RUN),
                arguments="overrides",
                brief="Remove overrides Arch Linux has caught up with",
                run=lambda checkout, args: overrides.run_remove(
                    checkout, args.arguments, args.force, args.dry_run
                ),
            ),
        ),
        default="check",
    ),
    Command(
        "local",
        "",
        "Compare or remove the packages of local/",
        brief="Compare or remove the packages of local/",
        subcommands=(
            Command(
                "check",
                "[PACKAGE...]",
                "Compare the packages of local/ with the AUR's packages they replace, and fail if the "
                "AUR has caught up with one, which then isn't needed any more",
                arguments="local-packages",
                brief="Compare the packages of local/ with the AUR's",
                run=lambda checkout, args: local.run_check(checkout, args.arguments),
            ),
            Command(
                "remove",
                "[--force] PACKAGE...",
                "Remove packages of local/ once the AUR has caught up with them (or with --force "
                "anyway), with their README.md rows, and commit",
                options=(Option(("--force",), "remove it even if the AUR hasn't caught up"), DRY_RUN),
                arguments="local-packages",
                brief="Remove packages of local/ the AUR has caught up with",
                run=lambda checkout, args: local.run_remove(
                    checkout, args.arguments, args.force, args.dry_run
                ),
            ),
        ),
        default="check",
    ),
    Command(
        "list",
        "",
        "List the packages, with --local only those of local/, or with --templates the build groups of "
        "pkgkiln.toml",
        brief="List the packages, or the build groups",
        options=(
            Option(("--local",), "only the packages of local/"),
            Option(("--templates",), "the build groups instead"),
        ),
        run=run_list,
    ),
    Command(
        "completion",
        "bash|zsh|fish|pwsh",
        "Print the completion script for a shell, see CONTRIBUTING.md",
        brief="Print the completion script for a shell",
        arguments=tuple(COMPLETION_FILES),
        run=run_completion,
    ),
    Command(
        "man",
        "install|remove",
        "Install the man pages, made from this help, where man finds them: aur-packages(1) and "
        "aur-packages-COMMAND(1) in man1 of $XDG_DATA_HOME/man (~/.local/share/man), which man-db "
        "looks in for a PATH with ~/.local/bin; or remove them again. Run it again after pulling a "
        "new version of the checkout, the pages aren't updated by themselves. help --man shows a "
        "page without installing it.\n\n"
        "KDE's help centre doesn't look in that folder by itself: MANPATH=:${HOME}/.local/share/man "
        "in ~/.config/environment.d/man.conf adds it for the next login, see CONTRIBUTING.md",
        subcommands=(
            Command(
                "install",
                "",
                "Install the man pages, replacing those of an earlier install. --dir writes them "
                "into a folder instead, without man-db's index, e.g. man1 of a package",
                brief="Install the man pages",
                options=(Option(("--dir",), "write them into DIR instead", "DIR", "dirs"),),
                run=lambda c, a: manpage_command("run_install", c.cwd / a.dir if a.dir else None),
            ),
            Command(
                "remove",
                "",
                "Remove the man pages",
                brief="Remove the man pages",
                run=lambda c, a: manpage_command("run_remove"),
            ),
        ),
        brief="Install or remove the man pages",
    ),
    Command(
        "help",
        "[--man] [COMMAND]",
        "Show this help, or a command's. On a terminal, it goes through $PAGER (less by default). "
        "--man shows it as a man page instead, with man",
        options=(Option(("--man",), "show it as a man page"),),
        arguments="commands",
        brief="Show this help, or a command's",
    ),
):
    TABLE.add(_command)

INTRO = """\
Usage: aur-packages COMMAND [PACKAGE...]

Commands work on all packages unless packages are given, by folder or name. The packages at the top \
level are the AUR's; local/ holds packages of ours that aren't on the AUR, overrides/ Arch Linux's \
packages with changes of ours (subtrees of Arch's packaging, in Arch's style). Both are built, checked \
and tracked here, but never published to the AUR: pull, push and adopt refuse them, and publish moves \
a package of local/ to the top level.

Run from a checkout (./aur-packages), it works on that one. From elsewhere, e.g. a symlink or a copy \
on PATH, it works on the checkout of the current directory, else the one $AUR_PACKAGES_HOME names, \
else the one the symlink points into.
"""


def wrap(text: str, initial: str = "", subsequent: str = "") -> str:
    """Text wrapped to the width of the help, never breaking paths or options at their hyphens."""
    return textwrap.fill(
        text,
        WIDTH,
        initial_indent=initial,
        subsequent_indent=subsequent,
        break_on_hyphens=False,
        break_long_words=False,
    )


# The groups of the overview, in its order; every command that isn't hidden is in one
GROUPS = (
    ("Publishing to the AUR", ("pull", "push", "adopt", "publish")),
    ("Packages outside the AUR", ("local", "overrides")),
    ("Updates and upstream", ("updates", "upgrade", "upstream", "pins", "keys", "maintainers")),
    (
        "Building and installing",
        (
            "build",
            "sync",
            "sysupgrade",
            "reinstall",
            "repo",
            "unneeded",
            "aur-status",
            "search",
            "info",
            "depends",
            "fetch",
        ),
    ),
    (
        "Checks and git hooks",
        (
            "check",
            "readme",
            "gitignore",
            "quoting",
            "environment",
            "pkgrel",
            "commit-msg",
            "prepare-commit-msg",
        ),
    ),
    ("Setup", ("setup", "sync-templates", "tray", "completion", "man", "list", "help")),
)

# What a command's arguments are called in its synopsis, by the completer of its arguments
ARGUMENTS = {
    "buildables": "[PACKAGE|TEMPLATE...]",
    "files": "FILE",
    "dirs": "DIR",
    "commands": "[COMMAND]",
    "arch-package": "PACKAGE",
    "repo-packages": "PACKAGE...",
}


def paragraphs(text: str, initial: str = "", subsequent: str = "") -> str:
    """Text of paragraphs (separated by blank lines) wrapped, each on its own."""
    return "\n\n".join(wrap(paragraph, initial, subsequent) for paragraph in text.split("\n\n"))


def synopsis(command: Command) -> str:
    """The synopsis of a command: its own, else its subcommands, options and arguments."""
    if command.synopsis:
        return command.synopsis
    if command.subcommands:
        return "|".join(sub.name for sub in command.subcommands if sub.run)
    parts = ["[OPTION...]"] if command.options else []
    if isinstance(command.arguments, tuple):
        parts.append("|".join(command.arguments))
    elif command.arguments is not None:
        parts.append(ARGUMENTS.get(command.arguments, "[PACKAGE...]"))
    return " ".join(parts)


def listing(entries: Sequence[tuple[str, str]], column: int = 0, indent: int = 2) -> str:
    """Names and their descriptions in two columns, the descriptions wrapped in theirs; a name
    too long for the column gets its description on the next line. The column fits the longest
    name, up to 32 characters, unless given."""
    column = column or min(max(len(name) for name, _ in entries) + indent + 2, 32)
    lines = []
    for name, text in entries:
        head = " " * indent + name
        if len(head) + 2 > column:
            lines.append(head)
            head = ""
        lines.append(wrap(text, head.ljust(column), " " * column))
    return "\n".join(lines)


def help_text() -> str:
    """The overview: the introduction, then each group's commands with their briefs."""
    lines = [wrap(p) if p and not p.startswith("Usage:") else p for p in INTRO.split("\n")]
    # One column for all groups, fitting the names of up to 12 characters
    column = max(len(name) for _, names in GROUPS for name in names if len(name) <= 12) + 4
    sections = []
    for title, names in GROUPS:
        commands = [TABLE.commands[name] for name in names]
        sections.append(f"{title}:\n" + listing([(c.name, c.summary()) for c in commands], column))
    outro = (
        "aur-packages COMMAND --help (or aur-packages help COMMAND) shows a command's options and details."
    )
    return "\n".join(lines) + "\n" + "\n\n".join(sections) + "\n\n" + wrap(outro) + "\n"


def command_help(command: Command, prog: str = "") -> str:
    """A command's help: its synopsis, its help in paragraphs, its subcommands and its options."""
    text = f"Usage: aur-packages {prog or command.name} {synopsis(command)}".rstrip() + "\n\n"
    text += paragraphs(command.help) + "\n"
    if command.subcommands:
        entries = [(f"{sub.name} {synopsis(sub)}".rstrip(), sub.help) for sub in command.subcommands]
        text += "\nCommands:\n" + listing(entries) + "\n"
    if command.options:
        entries = [
            (", ".join(option.names) + (f" {option.value}" if option.value else ""), option.help)
            for option in command.options
        ]
        text += "\nOptions:\n" + listing(entries) + "\n"
    return text


def page(text: str) -> None:
    """Write help text, through $PAGER on a terminal like git (less, with LESS=FRX unless LESS is
    set: it quits if the text fits on the screen, keeps colours and leaves the screen as it is)."""
    pager = os.environ.get("PAGER", "less")
    if not sys.stdout.isatty() or pager in ("", "cat"):
        sys.stdout.write(text)
        return
    env = {**os.environ, "LESS": os.environ.get("LESS", "FRX")}
    try:
        subprocess.run(pager, shell=True, input=text, text=True, env=env, check=False)
    except OSError:
        sys.stdout.write(text)


def wants_help(args: Sequence[str]) -> bool:
    """--help or -h among the options, before a -- that ends them."""
    for arg in args:
        if arg == "--":
            return False
        if arg in ("-h", "--help"):
            return True
    return False


def parser_for(command: Command, prog: str = "") -> argparse.ArgumentParser:
    """The argparse parser of a ported command, from its entry in the table."""
    parser = argparse.ArgumentParser(prog=f"aur-packages {prog or command.name}", add_help=False)
    for option in command.options:
        dest = option.dest()
        names = (*option.names, *option.aliases)
        if option.value is None:
            parser.add_argument(*names, dest=dest, action="store_true")
        else:
            choices = option.complete if isinstance(option.complete, tuple) else None
            action = "append" if option.repeat else "store"
            parser.add_argument(*names, dest=dest, metavar=option.value, choices=choices, action=action)
    if isinstance(command.arguments, tuple):
        parser.add_argument("choice", choices=command.arguments)
    elif command.arguments is not None:
        metavar = {"files": "FILE", "dirs": "DIR", "commands": "COMMAND"}.get(command.arguments, "PACKAGE")
        parser.add_argument("arguments", nargs="*", metavar=metavar)
    return parser


def run(root: Path, cwd: Path, argv: Sequence[str]) -> int:
    """Run the command of argv, the arguments after the program's name."""
    checkout = Checkout(root, cwd)
    if not argv or argv[0] in ("-h", "--help"):
        page(help_text())
        return 0
    name, args = argv[0], list(argv[1:])
    if name == "__complete":
        from aur_packages.completion import complete

        for line in complete(checkout, args):
            print(line)
        return 0
    if name == "help":
        # help --help is help's own page, like every command's --help
        if wants_help(args):
            page(command_help(TABLE.commands["help"]))
            return 0
        if "--man" in args:
            from aur_packages import manpage

            return manpage.run_help(args)
        target = TABLE.get(args[0]) if args else None
        if args and target is None:
            print(f"aur-packages help: unknown command: {args[0]}", file=sys.stderr)
            return 2
        page(command_help(target) if target else help_text())
        return 0
    command = TABLE.get(name)
    if command is None:
        print(f"aur-packages: unknown command: {name} (aur-packages help lists them)", file=sys.stderr)
        return 2
    target, prog = command, command.name
    if wants_help(args) and not (command.subcommands and args[0] in {s.name for s in command.subcommands}):
        page(command_help(command))
        return 0
    if command.subcommands and any(sub.run for sub in command.subcommands):
        subs = {sub.name: sub for sub in command.subcommands}
        if args and args[0] in subs:
            target = subs[args.pop(0)]
        elif command.default:
            target = subs[command.default]
        else:
            print(f"aur-packages {name}: expected one of {', '.join(subs)}", file=sys.stderr)
            return 2
        prog = f"{name} {target.name}"
        if wants_help(args):
            page(command_help(target, prog))
            return 0
    # Only help and the commands with subcommands have none, and they're handled above
    assert target.run is not None, f"{prog} has nothing to run"
    # The arguments after -- go to another program as they are
    rest: list[str] = []
    if target.passthrough and "--" in args:
        rest = args[args.index("--") + 1 :]
        args = args[: args.index("--")]
    try:
        parsed = parser_for(target, prog).parse_intermixed_args(args)
        parsed.passthrough = rest
        return target.run(checkout, parsed)
    except (SelectionError, MissingTools) as error:
        print(error, file=sys.stderr)
        return 1
