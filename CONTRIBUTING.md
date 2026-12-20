# Contributing

Thanks for helping with these packages. Each top-level directory is one AUR package, added via `git subtree` and published with aurpublish: this repository is where the packages are developed, the AUR is where they're published. Pull requests here are welcome; the maintainer publishes merged changes to the AUR, each package's commits becoming its AUR history.

For problems with a package, open an issue here or comment on its AUR page. Problems of the software itself belong upstream, the `url` of the PKGBUILD.

## Getting started

The tools of the checks are all in the Arch Linux repositories, apart from PSScriptAnalyzer, which comes with `powershell-editor-services` (this repository, or the AUR), and Mago (`mago`, AUR):

```bash
sudo pacman -S --needed base-devel devtools pacman-contrib namcap nvchecker jq \
  prek shfmt shellcheck shellharden ruff biome tombi rumdl typos systemd-lsp \
  editorconfig-checker reuse mypy python-pytest bats
```

`./aur-packages build` also needs aurutils, and the aarch64 builds `qemu-user-static-binfmt`; publishing to the AUR (`./aur-packages pull` and `push`) needs aurpublish. Each command checks first that the tools it needs are installed, and names their packages otherwise. Then install the git hooks, which run the checks on the staged files before each commit and check the commit message; `setup` checks first that the tools of the checks are installed:

```bash
./aur-packages setup
```

`./aur-packages` manages all packages, or the packages given: `pull` and `push` (aurpublish; `push` leaves out the packages without commits since their last push, which it records in `refs/aur-packages/pushed/`, `--force` pushes them anyway, and `--exclude` leaves packages out; it refuses a package whose history for the AUR has a commit without a PKGBUILD or .SRCINFO, which the AUR would refuse, e.g. after a merge with a side without the package, which needs a join commit as `publish` makes), `adopt` (merges the AUR's history of a package that was on the AUR before, deleted or taken over, so it can be pushed), `publish` (moves a package of `local/` to the top level, with its history, see [below](#packages-outside-the-aur)), `overrides` (adds, updates and removes Arch Linux's packages with changes of ours, see there too), `local` (compares the packages of `local/` with the AUR's and removes those it has caught up with, see there too), `updates` and `upgrade` (the `.nvchecker.toml` of each package: `updates` gives the results of `pkgctl version check` from one nvchecker run, which checks them in parallel instead of one after the other, `upgrade` upgrades the outdated ones as `pkgctl version upgrade` would, with their pins and checksums, a fractional pkgrel becoming `0.1` below the next release of what the package replaces, and then shows `upstream` for the upgraded packages, against their new versions), `pins` (pinned commits: offline as the hook does, or with `--online` and `--update` what each pin should be), `keys` (the PGP keys of `validpgpkeys` that each package ships in `keys/pgp`, `--fetch` adds missing ones), `upstream` (the upstream issues, pull requests and commits on GitHub the PKGBUILDs' comments refer to: their state, and whether the version a package builds contains a merged one, so that its backport can go), `check` (the hooks of `.pre-commit-config.yaml`), `build` (clean-chroot builds of packages and their dependencies from this repository, with aurutils, or of a build group of `pkgkiln.toml`, such as `powershell-full`), `sysupgrade` (`aur sync -u` with our packages first, see [below](#installing-them-with-aurutils)), `reinstall` (the installed packages rebuilt at the same version, see there too), `unneeded` (the packages of the aurutils repository nothing needs any more, see there too), `aur-status` (the AUR's packages of the aurutils repository to look at, see there too), `sync` (copies `templates/package` into the packages), `setup` (installs the git hooks), `tray` (a daily update check with a tray icon, see [below](#update-check-in-the-tray)), `man` (installs the man pages, see [below](#aur-packages-in-your-shell)) and `list` (the packages). See `./aur-packages help` for an overview, and `./aur-packages COMMAND --help` for a command's options; on a terminal, the help goes through `$PAGER` (`less`).

### `aur-packages` in your shell

To use it from anywhere, put it on PATH:

```bash
ln -s "$PWD/aur-packages" ~/.local/bin/aur-packages
```

Run from PATH, it works on the checkout of the current directory, so worktrees and other clones just work; elsewhere on the checkout `AUR_PACKAGES_HOME` names, or without it on the one the symlink points into (a copy instead of a symlink needs `AUR_PACKAGES_HOME`). It always runs that checkout's own `aur-packages`, and `./aur-packages` in a checkout always works on that one. The tooling is also a Python package (`pyproject.toml`, on its way to pkgkiln, see `docs/design/library.md`): installed, e.g. with `pipx install --system-site-packages .`, its `aur-packages` works the same way as the symlink, and so does `python -m aur_packages`.

```bash
export AUR_PACKAGES_HOME=~/Projects/AUR
```

The completions cover `aur-packages` and `./aur-packages`, with the commands, their options and the packages. Load them in your shell's configuration:

| Shell | Configuration | Line |
| --- | --- | --- |
| bash | `~/.bashrc` | `source <(aur-packages completion bash)` |
| zsh | `~/.zshrc`, after `compinit` | `source <(aur-packages completion zsh)` |
| fish | `~/.config/fish/config.fish` | `aur-packages completion fish \| source` |
| PowerShell | `$PROFILE` | `aur-packages completion pwsh \| Out-String \| Invoke-Expression` |

Or save them where the shell loads completions from: `aur-packages completion zsh > _aur-packages` in a folder of `$fpath`, `aur-packages completion fish > ~/.config/fish/completions/aur-packages.fish`.

The help is also available as man pages, made from the same texts: `aur-packages help --man [COMMAND]` shows one with `man`, and `aur-packages man install` writes them all to `~/.local/share/man/man1` (`$XDG_DATA_HOME/man`), where man-db looks with `~/.local/bin` on PATH, for `man aur-packages`, `man aur-packages-build` and `apropos aur-packages`. Run it again after pulling a new version of the checkout; `man remove` removes them.

KDE's help centre (and `man:` in Dolphin) doesn't find them there: its `man:` worker of kio-extras only looks in `man` next to a folder of `PATH`, not in `share/man` as man-db does, and Plasma's `PATH` usually lacks `~/.local/bin`. `MANPATH` in the environment of the session adds the folder; its leading colon keeps the system's manpath, for man-db and the worker alike. The session reads it at login:

```ini
# ~/.config/environment.d/man.conf
MANPATH=:${HOME}/.local/share/man
```

A typical change:

1. Edit the PKGBUILD (and its sources), then regenerate `.SRCINFO` with `makepkg --printsrcinfo > .SRCINFO`.
2. Build it in a clean chroot: `./aur-packages build <package>` builds it with its dependencies from this repository, `pkgctl build` works for a single package. With `--dependants`, it also builds everything of this repository that depends on the package, to run or to build, e.g. powershell and its modules after an upgrade of `dotnet-markdig`, which they only need to build: what someone building them from scratch gets.
3. Run `./aur-packages check <package>` and `namcap` on the PKGBUILD and the built package.
4. Commit each package on its own, with a message as described in [Commits](#commits-and-aurpublish).

The conventions below apply to every package. GitHub Actions runs `./aur-packages check` on every push and pull request.

### Installing them with aurutils

`./aur-packages build --add` adds the packages it built to the system's aurutils repository (the one `aur repo` picks), with their `-debug` packages and the AUR dependencies it built, once all of them have been built. It signs them and the database if the database is signed already or makepkg signs the packages it builds (`sign` in `BUILDENV` of its configuration), unless `--sign` or `--no-sign` says otherwise; a signed database needs signed packages. That includes the packages of `local/` and `overrides/`, which aren't on the AUR. Run it as the owner of the repository, e.g. from a clone in the home of the aurutils user. On a system that uses Arch Linux's testing repositories, it builds against them (`--testing`), as a package built against the stable ones can depend on a library soname that testing has replaced. As with `repo-add` and `aur build`, the files of the versions it replaces stay in the repository's folder; `-R` (`--remove`) deletes them, like `repo-add -R` and `aur build -R`. Don't leave them for a tool that picks the newest file of a folder by its own version comparison, like `repoctl update`, which takes `0.11.10-1` for newer than `0.11.10-1.1`. Like `aur build --chroot`, it leaves pacman's copy of the repository's database alone: `pacman -Syu` syncs it and installs the new packages.

The dependencies of this repository and of the AUR that the system's repository has in their current version come from there instead of being built again, as with aurutils' own chroot builds (`--system-repo`, the default with `--add` and for `sysupgrade`; `--no-system-repo` builds them all). A build that fails keeps the repository of what it built so far, in `~/.cache/aur-packages/builds` (`$XDG_CACHE_HOME`) rather than `/tmp`, so it survives a reboot, and prints the `--repo DIR` that continues where it stopped, for `build` and `sysupgrade` alike. With `--add`, it adds what it built to the system's repository already, apart from what a target that failed or wasn't built depends on, with what that depends on in turn and the other packages of its pkgbase: a new version of a library would otherwise come under dependants still built against the old one.

`./aur-packages sysupgrade [--sign|--no-sign] [-R] [-- AUR_SYNC_OPTION…]` replaces `aur sync -u`: it builds and adds our packages that are in the repository and have a newer version here, and those of `overrides/` and `local/` newer than the installed package they replace (Arch Linux's, or the AUR's for a rework in `local/`), which needn't be in the repository yet. It warns about those that wouldn't win over what they replace, an override not newer than Arch Linux's package or a package of `local/` not newer than the AUR's, which need a newer version or should go, and about those in the wrong folder (see [below](#packages-outside-the-aur)). Then it runs `aur sync -u` with the options given (e.g. `-- -K`) for the rest, leaving all of ours out, which it would otherwise replace with the AUR's; both sign as `build --add` does, and with `-R` delete the files of the versions they replace (`aur sync -R`). With `-R`, `sysupgrade` then also deletes every package file and signature of the repository's folder that its database doesn't list, older than the database: those of versions replaced without `-R`, two builds of a package between two runs, or a package `repo-remove` took out. It does so under `repo-add`'s lock, and leaves newer files alone, as a build adding a package meanwhile copies it into the folder before `repo-add` lists it. `sysupgrade --rebuild-all` replaces `aur sync --rebuild-all`, e.g. for a repository whose files a cleanup took: it builds all of ours the repository has, whatever their version, and then the rest, each pkgbase with an `aur sync --rebuild` of its own, after those it depends on, leaving ours out. One that fails, e.g. as it doesn't build against a new library of Arch Linux any more, doesn't stop the others, as it would in the one queue of `aur sync --rebuild-all`: they are listed at the end, and running the same command again tries them again, leaving out those rebuilt, which it keeps in `rebuild-all-<repository>` of `~/.cache/aur-packages/builds` until a run has rebuilt them all; `--ignore` after `--` leaves a package out. It leaves out those the repository has in a newer version than the AUR's (VCS packages apart, whose `pkgver()` sets theirs), built from a PKGBUILD changed here, which `aur sync --rebuild` would downgrade to the AUR's: a package upgraded before the AUR belongs in `local/`. After a package fails, the AUR has to answer before the next one: during an outage of the network or its DNS, where every `aur sync` would fail within seconds, it waits and then tries the package again, and stops after an hour without the AUR. `aur sync --rebuild-all` alone fails on ours, as it checks the dependencies of the AUR's versions: those of `local/` aren't on the AUR (`nginx-mod-lua` needs a newer `lua-resty-core` than the AUR's), and `aur depends` resolves a dependency that Arch Linux's repositories provide to an AUR package that provides it, whose name the repository filter doesn't know, e.g. `dotnet-sdk=11.0.1.sdk101` of `dotnet-build-deps` to `dotnet-sdk-9.0` ("invalid node: dotnet-sdk 9.0"); `-u` never gets there, as it leaves the packages that are up to date out with their dependencies. Ours take their dependencies from the repository only with `--system-repo` then, as its files may be what is broken.

`./aur-packages reinstall` reinstalls the installed packages that the aurutils repository has a newer build of at the same version, as `sysupgrade --rebuild-all` and `build --dependants --add` leave them: pacman only upgrades to a newer version and keeps the old builds otherwise. It runs `pacman -Syu` with them as targets, `aur/<name>` for a repository called `aur`, as root like aurutils (`$AUR_PACMAN_AUTH`, else `sudo`): pacman reinstalls a target at the same version and upgrades the rest with it, so nothing is left half upgraded. Run it as the user that installs packages, not the repository's owner; `-n` prints the command instead.

`./aur-packages unneeded` lists the packages of the aurutils repository that nothing needs any more, e.g. the dependencies of a package uninstalled since, and `--remove` removes them, with their files (`repo-remove -R` under its lock, signing the database if it is signed). A package is needed if it is installed, if a needed package depends on it, to run or to build (`depends`, `makedepends`, `checkdepends`: build dependencies stay, so builds take them from the repository instead of building them again), by name or by what it provides in a version that satisfies, or if a needed package of the same pkgbase is: the other packages of a split package and its debug package, which every build of it adds again. An installed debug package keeps only itself, not its pkgbase: makepkg's, named after the pkgbase with its description, not a package only called like one, such as `java-debug`. Run it as the repository's owner, then `pacman -Syu` syncs pacman's copy of the database (never `-Sy` alone, a partial upgrade).

`./aur-packages aur-status` lists the AUR's packages of the aurutils repository that need a look, apart from ours: orphaned, flagged out of date (since when), not on the AUR any more, or newer in the repository than on the AUR, built from a PKGBUILD changed here, which a rebuild from the AUR would downgrade (VCS packages apart, whose `pkgver()` sets theirs). One that is orphaned or out of date can be adopted, in `local/` until the AUR hands it over; one newer here keeps its changed PKGBUILD in `local/`. How long ago a package was last updated isn't a sign: many just had no release since.

The signatures use the key of `$GPGKEY` in the environment, else gpg's default key, as `aur build --sign` and `repo-add --sign` do; neither reads the `GPGKEY` of makepkg.conf. A user that signs the repository with a key of its own sets it as `default-key` in its `~/.gnupg/gpg.conf`, which works without a login shell as well, and keeps `GPGKEY` out of `/etc/makepkg.conf`, where it would be every user's (makepkg reads `~/.config/pacman/makepkg.conf` per user).

For makepkg to sign as well, which `build --add` and `sysupgrade` then follow, its `~/.config/pacman/makepkg.conf` adds `sign` to `BUILDENV` only with its own keyring. `aur sync -K` runs makepkg with the keyring of the sources' keys (`GNUPGHOME`, see [Building and checking](#building-and-checking)), which doesn't have the signing key, so makepkg would stop with "The key … does not exist in your keyring"; `aur sync -S` signs those packages itself, with the default key. The user's file is bash, sourced after the system's, and the last of `sign` and `!sign` wins:

```bash
#-- Specify a key to use for package signing
GPGKEY="<fingerprint>"
# Sign with the own keyring only: aur sync -K runs makepkg with its keyring
# for the sources' keys (GNUPGHOME), which doesn't have the signing key;
# aur sync -S signs those packages itself.
if [[ ${GNUPGHOME:-$HOME/.gnupg} -ef $HOME/.gnupg ]]; then
  BUILDENV+=(sign)
fi
```

#### Commands run as root

The builds of `build` and `sysupgrade` go through aurutils, which runs its chroot tools as root with `sudo`, or what `$AUR_PACMAN_AUTH` names. A user without a password prompt, like a dedicated aurutils user, needs the sudoers rules of aurutils' manual pages, which change with its releases, so they aren't repeated here:

- aur-chroot(1), *Avoiding password prompts*: `makechrootpkg` (with `SETENV`), `mkarchroot` and `arch-nspawn`, for all builds here
- aur-build(1), *Using a dedicated build user*: `aur-build--sync`, only for what the `aur sync` of `sysupgrade` builds without `--chroot`

Our builds use chroots of their own, in `/var/lib/aur-packages-chroot` (`$AUR_BUILD_CHROOT`) rather than aurutils' `/var/lib/aurbuild`: `x86_64` and `multilib-x86_64`, with `--testing` (which `--add` uses on a system with the testing repositories) `x86_64-testing` and `multilib-x86_64-testing`. The first build of each creates it with `mkarchroot`, but aur chroot creates a missing folder for it with `install -d` as root beforehand, which those rules don't cover; create the folders once instead:

```bash
sudo install -d -m 755 /var/lib/aur-packages-chroot/{x86_64,multilib-x86_64}{,-testing}
```

`build --target` also uses `x86_64-cross-aarch64`, and sets up the Arch Linux ARM root in `aarch64` as root itself, with `sudo` or what `$AUR_PACMAN_AUTH` names like aurutils (`install`, `bsdtar`, `systemd-nspawn`, `arch-nspawn`), once: run it the first time as a user with a password prompt rather than allowing those. `build --target i686` sets up the Arch Linux 32 root in `i686` the same way (`install`, `pacman-key`, `mkarchroot`, `arch-nspawn`), from Arch Linux 32's mirror, verified with its keyring, whose signature the master keys of Arch Linux 32 pinned in `aur_packages/build.py` have to certify.

### Update check in the tray

`./aur-packages tray install` sets up a daily check of the packages of the checkout it's run from, and a tray icon that shows its result:

- The systemd user timer `aur-packages-updates.timer` runs `aur-packages updates --state --retry` once a day (and after a boot that missed it), through `aur-packages-updates.service`. The units are linked from `systemd/` of the checkout; a drop-in (`~/.config/systemd/user/aur-packages-updates.service.d/checkout.conf`) names the checkout.
- The result goes to `~/.local/state/aur-packages/updates.json`: the outdated packages with their current and new version, the packages whose check failed, and the time of the check. A package whose check failed (no network, say) keeps its entry of the previous check; if no package could be checked, the file says so and the service tries again later, less often the longer it fails. Packages that hit GitHub's rate limit aren't failures: they keep their entries too, and a transient timer (`aur-packages-updates-retry-*`) checks only them again a minute after the limit resets. `./aur-packages push` removes a pushed package from the outdated ones once the version it pushed is at least the new one, instead of leaving it there until the next check.
- The check also compares the packages' Maintainer lines with their maintainers on the AUR (`./aur-packages maintainers --aur`): a mismatch, a package we no longer maintain there, one not pushed yet, and a package of `local/` that the AUR has handed to us (an accepted adoption request: move it to the top level) become notes in the state file, which keep the icon shown.
- With a GitHub token (see below), the check also looks up the references of the PKGBUILDs' `# upstream:` directives (see [PKGBUILD conventions](#pkgbuild-conventions), `./aur-packages upstream`): a merged pull request or a commit the packaged version contains, a pull request closed without being merged and a closed issue become notes as well, each saying that what we carry for it may go. The tray shows them with their page and a way to dismiss them, for a note that doesn't call for a change. Answers that can't change anymore (a closed pull request, a tag that contains a commit) are kept in `~/.local/state/aur-packages/upstream-cache.json`, so the daily check only asks about the open ones again.
- The check also looks up the watches of `watches.toml`: something the packages wait for, a package of Arch Linux's repositories (`archpkg`), testing included, e.g. a new .NET that a package waits for to move to a release that needs it. Once it exists, the watch becomes a note with the package's versions and repositories, and with what to do then, which the tray announces and shows until it's dismissed. Remove a watch once it's done.
- On a system with an aurutils repository, the check also lists what `./aur-packages aur-status` finds about the AUR's packages there, apart from ours: orphaned, flagged out of date, not on the AUR any more, or newer in the repository than on the AUR. Each finding is a note with the package's page on the AUR, which the tray announces once and shows until it's dismissed; dismissing one keeps only that finding away, so the package comes back when it's flagged again or falls behind another version.
- The tray icon (`aur-packages tray run`, started on login by `~/.config/autostart/aur-packages-tray.desktop`) is hidden in the tray's overflow while everything is up to date, and shows up while packages are outdated. Its menu lists them, the time of the last check and failed checks, and has *Check now* and *Copy upgrade command* (`cd <checkout> && ./aur-packages upgrade <packages>`). A desktop notification announces each new upstream version once.

The tray icon speaks the tray protocol of Plasma (StatusNotifierItem with a dbusmenu menu) itself, with `python-gobject`; copying needs `wl-clipboard`. `./aur-packages tray remove` removes the units and the autostart entry again. Run `tray install` again after moving the checkout.

The check makes about 20 requests to the GitHub API, which allows 60 an hour without a token, shared with everything else on the same IP address: a few checks within an hour, e.g. with `./aur-packages updates`, exhaust it. A GitHub token without any scopes raises the limit to 5000 an hour; put it into `~/.config/nvchecker/keyfile.toml`, which `updates` and `pkgctl` pass to nvchecker; only the `github` sources use it, not the `jq` ones that query api.github.com. The lookups of `./aur-packages pins --online`/`--update` and `upgrade`, which move the pins (`_commit`) to a new version, use it as well, or without a keyfile the token `gh` is logged in with (`gh auth token`); `upgrade` fails when it can't move a pin, e.g. after the rate limit, as the package would build the old sources under the new version:

```toml
[keys]
github = "ghp_…"
```

## Language

Comments, documentation, package descriptions and commit messages are in British English: licence for the noun (license the verb), -ise and -isation (`optimise`, `customisation`), colour, behaviour, catalogue. Names and quotes keep their spelling: identifiers, paths and file names (`license=()`, `LICENSE`, `/usr/share/licenses`), the names of licences and products (the MIT License, Pluralize.NET), text taken from upstream, and the licence texts a package installs. typos checks the spelling, American spellings included, and the commit messages too; the names it leaves alone, and the terms of software it accepts as they are (artifact, analyzer), are in `.typos.toml` (change `templates/package`'s).

## PKGBUILD conventions

- Maintainer line: `# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>`. As the [AUR submission guidelines](https://wiki.archlinux.org/title/AUR_submission_guidelines#Rules_of_submission) ask, the other maintainers and co-maintainers of a package on the AUR get a `# Maintainer:` line as well, and its previous maintainers and original submitter a `# Contributor:` line, after the Maintainer lines; so do others who changed it, the author of a commit always (the commit-msg hook checks it). Addresses are obscured one way, `name at domain dot tld` (`first dot last at example dot org`). The maintainers hook (`./aur-packages maintainers`) checks these lines; `./aur-packages maintainers --aur` compares the Maintainer lines with the AUR, whose usernames `maintainers.toml` maps to names, and says when a package of `local/` was handed to us there, which the daily update check shows in the tray as well. `./aur-packages adopt` rewrites the lines of an adopted package from the AUR's maintainers and its PKGBUILD there.

- Right after the Maintainer/Contributor lines, every PKGBUILD has exactly this header, so `shellcheck PKGBUILD` works without extra options:

  ```bash
  # shellcheck disable=SC2034,SC2154
  # shellcheck shell=bash
  ```

- Never disable SC2164. Write `cd … || exit` instead, even where makepkg's errexit makes it redundant.

- Variables a function sets for its commands, like a home or temporary folder of the tests, are `local -x` (or `VAR=value command` for one command), never `export`ed. makepkg runs `prepare()`, `build()`, `check()` and `package()` in its own shell, so an export stays for the functions after it and for makepkg's own steps: with the tests' `HOME`, its signing runs gpg on an empty keyring and fails, `strip` and `bsdtar` run from the tests' `PATH`, or in a `TMPDIR` that `check()` has removed. The environment hook (`./aur-packages environment`) checks `HOME`, `GNUPGHOME`, `TMPDIR`, `PATH`, `LD_LIBRARY_PATH`, `LD_PRELOAD` and `XDG_*`; a helper whose exports every function shares on purpose, like `_dotnet_env()`, may export others.

- Every patch a PKGBUILD applies (`patch`, `git apply`, `git am`) has an `# upstream:` directive in the comment right above it, which says what it is to upstream. The upstream hook (`./aur-packages upstream --check`) checks it; other changes, like a `sed`, can carry one as well. The prose of the comment explains the change, the directive only names it:

  ```bash
  # upstream: backport owner/repo#1      upstream's fix, until our version has it
  # upstream: pending owner/repo#1       our own proposal upstream, the same
  # upstream: workaround owner/repo#1    for an upstream issue, until it's fixed
  # upstream: none, the system's zlib    ours only, with the reason
  ```

  A reference is a pull request or issue (`owner/repo#1`, its URL, `#1` of the package's own repository) or a commit (`owner/repo@0e3f7dbc`), several separated by spaces. The daily update check turns them into notes (see [Update check in the tray](#update-check-in-the-tray)) once the packaged version contains the merged pull request or commit, the pull request is closed without being merged, or the issue is closed. The packaged version of the reference's repository is the package's source of it at its tag or commit, or a git submodule of the package's own repository; another source pinned at a commit past a release is a backport itself, of what the pin is for, which can go once a release has it (`# upstream: backport` above the pin). References in the prose don't become notes; `./aur-packages upstream` lists them all, with their directives' verbs, a reference of the prose with the verb of its comment's directive in parentheses, e.g. `(none)` for a commit a patch reverts, as context that wants nothing done.

- Architectures: `arch` lists the values of `CARCH` the package builds and works on; makepkg knows no list of them, it only refuses a `CARCH` that isn't in the array. Only an Arch Linux port's `CARCH` means anything: `x86_64` (Arch Linux), `aarch64` and `armv7h` (Arch Linux ARM), `i686` and `pentium4` (Arch Linux 32). `arm` and `armv6h` are gone, Arch Linux ARM ended ARMv5 and ARMv6 in 2022.
  - `any` is for packages without native code (scripts, Java, Python, .NET libraries without native assets): the same package installs on every architecture.
  - Native code gets `aarch64` next to `x86_64` wherever it builds and its `check()` passes there: `./aur-packages build --target aarch64-native` builds it in Arch Linux ARM under QEMU. The faster cross build, `--target aarch64`, only sets `CARCH`: a PKGBUILD that compiles has to build for it itself, following `$CARCH` (a .NET RID) or compiling against the Arch Linux ARM root in `$ROOTFS_DIR` (see powershell), else its compilers build for x86_64. It refuses packages that compile without either, and fails a cross-built package that has programs or libraries for x86.
  - Toolchains that build for every port without changes, like Go, list all the living ones: `arch=(i686 pentium4 x86_64 armv7h aarch64)`.
  - `./aur-packages build --target i686` builds the packages for `i686` (and `any`) in Arch Linux 32, natively: an x86_64 kernel runs its programs, under `setarch i686`, so no QEMU is needed. It catches what only 32-bit code shows, like a struct field that is `int` there (`-Wsign-compare` on `statfs`'s `f_type`), before upstream's CI for 32-bit does. Its dependencies come from Arch Linux 32's repositories and this one; .NET has no build for 32-bit x86, so it refuses packages that need it.
  - What only exists for x86 stays `x86_64`: the game servers' libraries and plugins, `lib32-*`, vendor binaries, and the packages of `overrides/`, which keep Arch Linux's.

- Quoting in the metadata arrays (`arch`, `license`, `depends`, `optdepends`, `options`, `backup`, …): plain words stay bare (`arch=(x86_64 aarch64)`, `options=(!debug)`), literal text that needs quotes gets single quotes (`'powershell>=7.6.9-3'`, `'git: for git sources'`), double quotes only where something expands or the text has an apostrophe (`"dotnet-runtime-$_dotnetsdkver"`), around the whole word. Scalars like `pkgdesc` and `url` are left as they are. The quoting hook checks it (`./aur-packages quoting`).

- Checksums: always both `sha512sums` and `b2sums` (per-arch variants too), never sha256-only or b2-only. Before running `updpkgsums`, seed both arrays (e.g. `'SKIP'`); with empty arrays it falls back to sha256.

- PGP signatures: verify upstream's signatures wherever upstream signs what the package builds, and check for them with every new package and new source:
  - A signed git tag: `?signed` on the source (`git+$url#tag=v$pkgver?signed`).
  - A detached signature (`.asc`, `.sig`, `.sign`): its own source, `'SKIP'` in both checksum arrays.
  - `validpgpkeys` holds the fingerprint of the *primary* key, also when a subkey signs, as makepkg compares it with the primary key's; a comment above it names whose key it is and, where upstream documents it, where.
  - Each key is shipped in the package as `keys/pgp/<fingerprint>.asc` (see [Per-package files](#per-package-files)): `./aur-packages keys --fetch <package>` adds it, the keys hook checks it. The hook also checks that `validpgpkeys` and a signed source come together: without a signed source makepkg ignores `validpgpkeys` and verifies nothing, and without `validpgpkeys` it accepts only the keys of the builder's keyring that it trusts, so the package builds for its maintainer and fails for everyone else; makepkg says neither.
  - Not usable: SSH signatures, which makepkg can't verify, and commits signed only by GitHub's web-flow key (a merge in its web interface), which say nothing about who wrote them. A pinned commit signed by a developer's own key only stays verifiable while every pin lands on such a commit, so it isn't worth `?signed` either.

- Bump pkgrel when the built package changes (files, depends, licence, other metadata). Style-only or packaging-only changes don't get a bump.

- Go packages keep `GOPATH` inside `$srcdir`.

- PowerShell code goes into `.ps1`/`.psm1` files shipped as sources (annotated 0BSD in REUSE.toml), not inline `pwsh -Command '…'` blocks, so editors can support it. Pass values from the PKGBUILD as script parameters (`pwsh -NoProfile -NonInteractive -File "$srcdir/script.ps1" -Param "$value"`) instead of splicing shell variables into the code.

## Building from source

- Build dependencies from source wherever possible instead of using prebuilt binaries, especially PowerShell Gallery modules: build them from their upstream repositories (see powershell's `build-modules.ps1`/`powershell-modules.psm1`). For unmaintained or untagged modules, use the latest commit, as it may contain fixes that were never released.
- .NET packages build with the latest .NET SDK in the repositories (`dotnet-sdk`, versioned like `dotnet-sdk-10.0`), not the version upstream pins in `global.json`.
- Take .NET runtime packages from `dotnet-source-built-artifacts` instead of nuget.org where they're available, so they match the source-built .NET they run on (see powershell's `prepare()`: package source mapping in a generated `nuget.config`, `arch-x64` RID).
- The tooling's support for them, the aliasing of the selectors below (`build --dotnet-bin`, `--nuget-bin`), the targets .NET doesn't build for and the pins from NuGet and the VMR, is the .NET plugin (`aur_packages/plugins/dotnet.py`), which `pkgkiln.toml` enables.
- Two selector packages decide where the build dependencies come from, and .NET packages makedepend on them rather than on what they choose:
  - `dotnet-build-deps-10.0` (one per .NET version, like the SDK the packages build with): .NET itself, the source-built one of Arch with its artifacts, the reference packages and IO.Ports' native package, pinned to the exact release of the SDK. `dotnet-build-deps-10.0-bin` picks Microsoft's .NET and nuget.org instead: the SDK of the current .NET (`dotnet-sdk-bin`), which builds for .NET 10 as well, as the packages of .NET all come from nuget.org, with the runtimes of .NET 10, pinned to the SDK's exact release the same way. Both are versioned like their SDK (`10.0.14.sdk114`: runtime, feature band and patch). They conflict with each other's packages, so two builds of .NET (different feature bands and versions) never mix. `dotnet-build-deps`, the selector of Arch Linux's current .NET (the unversioned `dotnet-sdk`, .NET 11), stands in for the versioned selector of its version (`dotnet-build-deps-11.0`), as Arch Linux's unversioned packages stand in for the versioned ones; its reference packages and IO.Ports' native package are the unversioned ones too, while those of an earlier .NET have PKGBUILDs of their own (`dotnet-source-build-reference-packages-10.0`, `dotnet-system-io-ports-native-10.0`). A .NET Arch Linux doesn't have yet, e.g. a prerelease, only has the -bin selector, which `./aur-packages build` then uses; of a source-built and a -bin selector that provide the same name, it takes the source-built one, unless `--dotnet-bin` says otherwise.
  - `powershell-build-deps` and `powershell-editor-services-build-deps`: our source-built libraries for powershell and PSES, separate packages so that building powershell alone doesn't build PSES's (makepkg installs the depends of all packages of a split PKGBUILD). `powershell-build-deps-bin` is split into a -bin package for each and ships nothing, so upstream's pins come from nuget.org.
  - NuGet packages are installed as local feeds: our libraries in `/usr/share/nuget/packages`, the packages built from the VMR's sources (the reference packages, IO.Ports' native package) in `/usr/share/nuget/dotnet-10.0/{reference-packages,packages}`, so a feed only holds packages of one build, like the source-built artifacts.
  - Consumers pick their feeds by what's installed (artifacts, our libraries in `/usr/share/nuget/packages`, the reference packages and IO.Ports' native package in `/usr/share/nuget/dotnet-10.0`), adding local feeds only when they exist (NuGet fails on missing ones). `_check_prebuilt` lets nuget.org binaries through only with the matching -bin selector installed (`pacman -T`).
- Publish .NET assemblies with ReadyToRun wherever possible (`-p:PublishReadyToRun=true`).
  - The SDK doesn't list `arch-x64` for crossgen2 packs, so ReadyToRun would use the `linux-x64` crossgen2 from nuget.org. Pass `-p:CustomAfterMicrosoftCommonTargets=$srcdir/crossgen2-pack.targets` (see powershell) to get the source-built one.
  - `PublishReadyToRun` only works for .NET (Core) projects. Assemblies targeting netstandard or .NET Framework, like most PowerShell modules, are compiled with crossgen2 directly against the runtime and `$PSHOME` (see powershell's `Invoke-ReadyToRunCompiler`). Skip copies of assemblies the runtime or `$PSHOME` already provide, as those aren't loaded.

## Per-package files

Besides `PKGBUILD` and `.SRCINFO`, every package has:

- `LICENSE` (0BSD, "Arch Linux Contributors") and `LICENSES/0BSD.txt` as a symlink to `../LICENSE`
- `REUSE.toml` annotating packaging files as 0BSD; patches derived from upstream are annotated with the upstream licence
- `.gitignore`: the toptal `archlinuxpackages` template, plus the checkout directory for git sources (e.g. `ergo/`) and downloaded sources the template doesn't cover (e.g. `*.nupkg`). Its `*.log` covers the build logs that `makechrootpkg` moves next to the PKGBUILD. The gitignore hook (`./aur-packages gitignore`) checks that each package's has the template's patterns, with its own lines anywhere
- An entry in README.md's package table, its description the package's pkgdesc: add it with a new package and keep it in sync when pkgdesc changes. The readme hook (`./aur-packages readme`) checks the rows: one for each package, with its link (the AUR's, or its folder for `local/` and `overrides/`), the packages of a split package (the one named like the pkgbase first, which the version badge shows) and its pkgdesc, and prints the row a package should have
- `keys/pgp/<fingerprint>.asc` for each key of `validpgpkeys`, like Arch Linux's packaging (`export-pkgbuild-keys`), so the sources can be verified without a keyserver, also once a key is gone from them: `./aur-packages keys --fetch <package>` adds them, the keys hook checks them
- `.nvchecker.toml` for update checks (except VCS `-git` packages and sources without a usable upstream repo)
- `.editorconfig`, `.pre-commit-config.yaml` and `.typos.toml`, copies of `templates/package` (`./aur-packages sync`), so the package can be formatted and checked on its own. Change the template, not the copies; `./aur-packages sync` writes the top-level configuration from it as well.

## Packages outside the AUR

Two folders hold packages that are built and checked here, but never published to the AUR (`./aur-packages pull`, `push` and `adopt` refuse them):

- `local/<package>/`: packages of ours that aren't ours to publish, e.g. a rework of someone else's AUR package. They follow all the conventions of this file, like the packages at the top level. `git mv` moves one there; `./aur-packages publish <package>` moves one back to publish it, with `--section` for its table in README.md (default: Other; the sections are those of `pkgkiln.toml`). A plain `git mv` back would break the history `push` pushes: it would start at the move, and for a package that was at the top level before, `git subtree split` would take the whole repository's history. `publish` instead joins the package's earlier history at the top level, the AUR's included, and its commits in `local/`, then moves its row in README.md and commits; `push` publishes it. A package the AUR has another history of, e.g. one taken over, needs `--adopt` once it's ours there, which merges that history as `adopt` does. `./aur-packages local [check]` compares them with the AUR's packages they replace and says when one can go, as the AUR's has caught up; `local remove <package>` removes one, with its README.md row, as `local: drop <package>, the AUR has <version>`, or with `--force` anyway.

- `overrides/<package>/`: Arch Linux's packages with changes of ours, e.g. fixes that aren't released yet. Each one is a subtree of Arch's packaging repository, with our changes as commits on top, and keeps Arch's style, so that Arch's updates merge cleanly and a fix can go back to Arch as it is. `./aur-packages overrides` manages them:

  - `overrides add <package>` imports Arch's packaging of a package, under its pkgbase (`fwupd` for `fwupd-docs`), as a subtree with the merge commit `overrides: add Arch Linux's <pkgbase> packaging`, and prepares the first commit of our changes without committing it: its row in README.md, a `.gitignore` for its downloads with its REUSE annotation, and a `pkgrel` below Arch's next release (`2.1.9-1.1` after Arch's `2.1.9-1`), so that pacman replaces it with Arch's package then. Fill in the row and the pkgrel's comment, add the changes, and commit them as `upgpkg: <pkgbase> <version>`.
  - `overrides pull <package>` merges Arch's updates (`overrides: merge Arch Linux's <pkgbase> <version>`), for an override still needed after Arch's next release.
  - `overrides [check]` compares them with the version pacman would install, from Arch's repositories in the order of pacman.conf (the testing ones included), and says when one can go; `overrides remove <package>` removes one Arch has caught up with, with its README.md row, or with `--force` anyway. Both `remove` commands delete what the package's `.gitignore` ignores (downloads, git checkouts, build logs), which `reuse lint` would see once the `.gitignore` is gone, and refuse a package folder with untracked files it doesn't ignore.

  By hand, these are `git subtree add` and `pull` of `https://gitlab.archlinux.org/archlinux/packaging/packages/<pkgbase>.git`, keeping the `git-subtree-*` lines of the merge's message, which `git subtree` reads. Patches carry a comment with their upstream issue or pull request, in Arch's style rather than an `# upstream:` directive. Besides the patches, an override only adds a `.gitignore` for its downloads and their REUSE annotations. The style hooks leave overrides out; .SRCINFO, the checksums, REUSE and the downloads check still cover them. An override we keep for longer can get the files of `templates/package` and our conventions, and is then checked fully.

Which of the two a package belongs in follows what it replaces: an override always replaces a package of Arch Linux's repositories, and moves to `local/` once Arch drops it (e.g. to the AUR); a package of `local/` is never in Arch's repositories, and moves to `overrides/` once Arch has it. A package of `local/` needn't be on the AUR, but where it is, it replaces the AUR's. Like an override's, its version is above what it replaces but below that one's next release: at the same pkgver, a pkgrel with a `.1` (`0.11.10-1.1` for the AUR's `0.11.10-1`), with a comment saying why. So aurutils and pacman never take one for the other, it's clear which build is ours, and the next release of what it replaces wins again. On the AUR, a pkgrel is always a whole number, as there's nothing to sit above: give a package of `local/` the next whole one before `publish` moves it to the top level, which refuses it otherwise, and the pkgrel hook checks the top level. `sysupgrade` warns about packages in the wrong folder, and about those not newer than what they replace.

Commands take these packages by folder or by name (`./aur-packages build ghidra`), and `build` resolves dependencies on them, so a package builds against an override of its dependency. Their commits use the package name as the scope (`upgpkg: ghidra 12.2-0.1`, `ghidra-mcp: …`).

## Commits and aurpublish

- One commit per package.
- Message summary, the Arch convention rather than Conventional Commits (versions come from upstream, and each package's commits become its AUR history):
  - `upgpkg: <pkg> <ver>-<rel>` when pkgver/pkgrel changes, e.g. `upgpkg: powershell 7.6.9-22`.
  - Otherwise `<scope>: <summary>`, where the scope is the package directory, or the top-level file or directory for changes outside packages (e.g. `README.md:`, `aur-packages:`, `templates:`, `.github:`). The summary is lowercase and imperative (`add …`, `fix …`, `drop …`), without a trailing period.
- The prepare-commit-msg hook (`./aur-packages prepare-commit-msg`) fills in the summary of an empty message from the staged changes: the whole `upgpkg:` summary when they change a package's version (the staged .SRCINFO against HEAD's), else the scope, followed by the summary you write. Changes in several scopes get a comment saying so instead.
- The body lists the changes. The commit-msg hook (`./aur-packages commit-msg`) checks the summary: the scope has to exist, and the version in `upgpkg:` has to match the staged .SRCINFO. It checks the spelling of the message with typos as well.
- Regenerate .SRCINFO yourself (`makepkg --printsrcinfo > .SRCINFO`), the git hook only checks it. The hook (`./aur-packages setup`, prek or pre-commit) runs the checks below on the staged files and replaces aurpublish's hooks, so commit normally; don't bypass it.

## Building and checking

- Every disabled, skipped or removed test gets a comment saying why. If it's an upstream bug, link the upstream issue (open one if there is none yet). Disable as little as possible: a single test or context rather than a whole file.
- Everything passes `./aur-packages check`, which runs the hooks of `.pre-commit-config.yaml`: formatting (shfmt, ruff, Biome, tombi, rumdl, Mago, settings in `.editorconfig`), linting (shellcheck, shellharden, ruff, Biome, tombi, rumdl, systemd-lsp, PSScriptAnalyzer, Mago, editorconfig-checker), spelling (typos), `reuse lint`, the quoting of the metadata arrays, the variables of makepkg's environment the PKGBUILDs set (`./aur-packages environment`), pinned commits that match a pkgver like git describe's (`2.2.r83.g4b8b3d3`, `./aur-packages pins`), README.md's package tables (`./aur-packages readme`), the template's patterns in each `.gitignore` (`./aur-packages gitignore`), the keys of `validpgpkeys` in `keys/pgp` (`./aur-packages keys`), the Maintainer and Contributor lines (`./aur-packages maintainers`), up-to-date .SRCINFO files and checksums of the local sources, which a formatter may have changed (run `updpkgsums` then). Formatters fix files themselves; run the check again afterwards. After `updpkgsums`, which aligns the checksums its own way, run shfmt on the PKGBUILD (`./aur-packages upgrade` does).
- A PKGBUILD helper whose breakage no build would show gets a bats test in `tests/pkgbuild`, which runs against every PKGBUILD's copy of it (the bats hook): `_check_prebuilt` passes either way if it misses a prebuilt binary from nuget.org. A new copy is tested without further ado; one that is meant to behave differently, like powershell's, which lets .NET's own packs through, goes into the test's groups.
- No editor modelines in any file (`# vim:set …`, `-*- mode -*-`): `.editorconfig` sets the indentation and the other settings for every editor.
- termux-language-server only runs on request (`./aur-packages check --manual`), as it has false positives: it only knows installed packages and paru's list of AUR packages (termux/termux-language-server#44), keeps the quotes of single-quoted names (termux/termux-language-server#43), takes names with an expansion like `"$pkgname-bin"` apart (termux/termux-language-server#45), and doesn't accept SPDX license expressions or `LicenseRef-` (termux/termux-language-server#24). Its warnings about x86_64 and vscode-powershell's split makedepends come from namcap, for the `case "$CARCH"` mappings and the editors its packages conflict over.
- Also lint with `namcap PKGBUILD` and `namcap` on the built package.
- Where an unquoted variable relies on word splitting, e.g. to add nothing when it's empty, use an array instead of disabling shellharden.
- PHP passes Mago's formatter, linter and analyser, warnings included. What a script only loads at runtime, like the classes of the software it's packaged with, is declared in a `*.stub.php` file next to it, which the package's `mago.toml` includes (see sourcebans-pp).
- PowerShell scripts (`.ps1`/`.psm1`) are PSScriptAnalyzer-clean with its default rules, information level included (`Invoke-ScriptAnalyzer -Path script.ps1`). Suppress a rule only where the code can't comply, with `[Diagnostics.CodeAnalysis.SuppressMessageAttribute('Rule', '', Justification = '…')]` saying why.
- Clean-chroot builds: `pkgctl build`, or `./aur-packages build` for a package with its dependencies from this repository. A local `makepkg -fCd` is fine for a quick check, but may lack makedepends.
- `build` and `sysupgrade` download a package's GitHub archives (`github.com/OWNER/REPO/archive/REF.tar.gz`) before makepkg, into `SRCDEST` or the package's folder, where makepkg finds them. GitHub serves them from codeload, which throttles them by IP address whatever the token, and can refuse the archive of a large repository (azure-sdk-for-net) with HTTP 429 for hours. An archive GitHub refuses is rebuilt from a shallow `git fetch` of its ref, with `git archive` and `gzip -n` as GitHub makes them, and used only if it has the PKGBUILD's checksums, so the PKGBUILDs keep their archives for everyone else.
- Before building anything, `build` and `sysupgrade` check that makepkg has the PGP keys the packages need (`validpgpkeys`), the AUR dependencies' included: chroot builds verify with the keyring of `aur sync -K` (`$AUR_SYNC_GNUPGHOME`), into which they import the keys this repository ships; your own keyring is only checked. Missing keys stop the build with the packages that need them; `-K` (`--auto-key-retrieve`) fetches them from a keyserver instead, like `aur sync -K`.
- Sanitiser test builds: `./aur-packages build --sanitize=undefined` (or `address`, or `address,undefined`) builds packages and their dependencies with the sanitisers, by the flags of a makepkg.conf of its own, and keeps their repository; `check()` runs on them, and the reports go to the build's output. Never part of a PKGBUILD or a published package. Shared libraries take the sanitiser's runtime from the program that loads them, so a game server needs it in `LD_PRELOAD` (`/usr/lib/clang/<version>/lib/i386-pc-linux-gnu/libclang_rt.ubsan_standalone.so` for 32-bit servers).
- 32-bit packages (`lib32-*`) and packages that build 32-bit code depend on `lib32-*` packages of multilib, in their (make)depends; `./aur-packages build` builds those in a multilib chroot with `multilib-devel`, like `pkgctl build --repo multilib`.
