# pkgkiln: a library of our own for AUR packages and a local repository

Status: draft for review.

## Why

`aur-packages` began as the tool of this repository and now wraps aurutils (`aur sync`, `aur build`,
`aur repo`, `aur query`, `aur chroot`) and aurpublish so thoroughly that it does most of their work
itself, and works around them where it can't:

- `sysupgrade` has to run before `aur sync -u`, builds ours, then hands aurutils the rest with ours
  in `--ignore`; `--rebuild-all` runs `aur sync --rebuild` per package because one queue stops at the
  first failure, and waits for the AUR during an outage.
- `aur sync -K` runs makepkg with a keyring of its own, so makepkg can't sign with the user's key:
  the user's makepkg.conf has to tell the two cases apart (CONTRIBUTING.md's `GNUPGHOME` snippet).
- `unneeded` reconstructs what aurutils doesn't model at all, from the installed packages of one
  host, which is the wrong root for a repository other machines use (the server's).
- `aurpublish` is used for `git subtree split` and push only; its hooks are removed, and `push`,
  `adopt` and `publish` add the bookkeeping it lacks (pushed refs, join commits).

Of the 8,300 lines of `pkgkiln/`, about 400–500 are specific to our package set (the .NET
selectors and NuGet/VMR pins, the PowerShell build templates, the README's sections). The rest is
two general tools: the upkeep of a monorepo of AUR packages, and a front end for a local
repository. The design makes those a library with a CLI, and our package set one user of it.

## The model, after vcpkg

vcpkg has *registries* (git repositories of ports at known, configurable locations, with a
baseline) and *installations* that consume them. Ours:

- **Registries**: where PKGBUILDs come from, in order of precedence.
  - A *local registry* is a git checkout of PKGBUILDs, at a configured path, with an optional
    remote it is kept in sync with: this repository, with its layout (top level, `local/`,
    `overrides/`). Several are possible, e.g. a private one over a shared one.
  - The *AUR* is the last, implicit registry: its RPC for metadata, git clones in a cache for the
    PKGBUILDs, optionally through the GitHub mirror (today's `AUR_FETCH_USE_MIRROR`).
  - A name resolves to the first registry that has it, so ours shadow the AUR's without
    `--ignore` lists.
- **Repositories**: local pacman repositories (database and package files, signed or not) that
  this tool owns, as aurutils' `aur repo` does. Usually one *system repository*, in pacman.conf,
  that pacman on this host or others installs from; and any number of *development repositories*,
  not in pacman.conf, that only builds use: to build and test packages nobody installs here
  (sourcemod-dev), or a collaborator's registry, without them mixing with what the system runs.
- **Builds** turn registry entries into packages of a repository, in clean chroots.

Configuration, TOML, system-wide in `/etc/pkgkiln/config.toml`, per user in `~/.config/pkgkiln/`:

```toml
[registry.ours]
path = "/home/aurutils/aur-packages"
remote = "https://github.com/ChrisTX/aur-packages.git"
plugins = ["dotnet"]          # loaded from the registry, see Plugins

[registry.aur]
mirror = "github"             # or "aur"

[repo.aur]                    # the system repository, in pacman.conf
path = "/var/lib/aurutils-repo"
# sign = false                # signed by default, opt-out
testing = "auto"              # build against testing when pacman.conf enables it

[repo.dev]                    # a development repository, not in pacman.conf
path = "/var/cache/pkgkiln/dev"
registries = ["ours"]         # what it builds from; default: all

[build]
method = "chroot"             # default; or "local"
user = "pkgkiln-build"        # local builds; "self": the running user
chroot = "/var/lib/pkgkiln/chroot"

[signing]
key = "<fingerprint>"         # else gpg's default key

[keys]
# fetch = false               # fetching missing keys is the default, opt-out
```

## Repositories and explicit packages

Each repository has a state folder of its own in `/var/lib/pkgkiln/repos/<name>/`, not next to its
database: a repository's folder is often served over HTTP as it is (the server's,
`repo.rev-crew.info`), and the state is the owner's, not its users'. In it:

- **explicit**: the packages someone asked for, like pacman's install reason. `pkgkiln add NAME`
  builds a package and marks it explicit; whatever it pulls in to run or to build is a dependency.
- **reviewed**: per package the registry commit last reviewed (see Sync).

What is needed follows from the explicit packages alone: their closure over `depends`,
`makedepends` and `checkdepends` (build dependencies stay, so builds take them from the repository),
by name or by what is provided in a satisfying version, plus the other packages of a needed pkgbase
(split packages, debug packages). This is today's `unneeded` with a different root: the repository's
own explicit list instead of the installed packages of one host, which is right for the server,
whose repository other machines install from. A host can still add its installed packages as roots
(`pkgkiln repo explicit --from-installed`), as a one-off import or as a setting.

One system repository rather than one per source (the AUR's, ours, a collaborator's): pacman
resolves a name to the first repository that has it, which would make the order in pacman.conf a
second, hidden precedence next to the registries'; a dependency between two of them would make one
repository's autoremove depend on the other's explicit list; and signing, the timer and `sync` would
have to handle each. Where the packages came from is the registries' business, which the database
needn't repeat. Development repositories are the exception that is worth it, as their packages never
reach pacman.conf.

Commands, after pacman's:

- `pkgkiln add NAME…`: build the packages with what they need and add them, explicit.
- `pkgkiln remove NAME…`: take packages out of the repository, with their files, and then the
  dependencies only they needed (as `pacman -Rs`); `-n` shows what would go first. A package
  another explicit one still needs stays, with a message saying which (as pacman refuses to break
  dependencies); `--cascade` takes those out too (`pacman -Rc`). `--uninstall` also removes them from
  this host (`pacman -Rs`, as root through `$AUR_PACMAN_AUTH`/sudo), before the repository, so pacman
  never sees a package vanish from under an installed one.
- `pkgkiln repo explicit NAME…` / `pkgkiln repo asdeps NAME…`: change the reason (`pacman -D`).
- `pkgkiln repo autoremove [-n]`: remove what isn't needed, with its files, under `repo-add`'s lock.
- `pkgkiln repo clean`: the files the database doesn't list, older than it (today's `sysupgrade -R`).
- A systemd timer may run `autoremove` and `clean`, as `paccache.timer` does for pacman's cache.

### The database

pkgkiln reads and writes the database itself, in the format pacman and `repo-add` share, which is
small and stable:

- A tar archive, compressed by its extension (`.tar.zst`, `.tar.xz`, `.tar.gz`), with a folder per
  package, `<name>-<version>/`, holding a `desc`: `%FIELD%` lines each followed by its values, from
  the package's `.PKGINFO` (name, base, version, description, groups, licences, arch, build date,
  packager, replaces, conflicts, provides, the four kinds of dependencies) and from the file itself
  (`FILENAME`, `CSIZE`, `ISIZE`, `SHA256SUM`, and `PGPSIG` only when asked, as `repo-add
  --include-sigs`: pacman fetches the `.sig` files instead).
- The `.files` database: the same, with a `files` list of each package's paths as well.
- `<repo>.db` and `<repo>.files` as symlinks to the archives, a `.sig` of each when signed, and the
  previous archives kept as `.old`.

`repo-add` is 745 lines of shell around that, and rewrites the whole archive for each call, after
extracting it to a temporary folder. pkgkiln instead:

- Writes once per run: a `sync` that adds forty packages and removes three is one new database, not
  forty-three, and the state (explicit list, reviewed commits) changes in the same step.
- Takes `repo-add`'s lock, `<db>.lck` created exclusively with its PID, waiting like `-w`, so
  `repo-add`, aurutils and pkgkiln never write the same repository at once during the move.
- Writes the new archives under a temporary name and renames them into place, signatures first,
  so a client never downloads a database whose signature belongs to another.
- Reads `.PKGINFO` and the file list with Python's `tarfile`, which reads zstd itself since 3.14,
  and verifies a package's signature before it lists it (`repo-add -v`), refusing a downgrade
  unless asked (`-p`).

Reading the host's databases (the sync databases, the local one with its install reasons) goes
through pyalpm (extra, already installed), which also gives vercmp and dependency satisfaction, as
pacman computes them; our own repositories' databases are read by the same code that writes them.
Tests compare its output with `repo-add`'s for the same packages, field by field.

## Publishing a repository

A repository can be served to other machines, as the server's is: nginx serving its folder
statically (`autoindex`), with the signing key next to it (`repo-gpg.asc`). pkgkiln covers both
ends, without touching a web server's configuration on its own:

- **Owner**: `pkgkiln repo publish NAME` sets the repository's public URL and writes what serving it
  needs next to the database: the public key of its signing key (`<repo>.asc`), and a short
  `README` with the pacman.conf lines. `--web nginx` (or `caddy`, `apache`) prints a configuration
  snippet from a template, to include into a server block (a `location` with the folder as `alias`,
  `autoindex`, the database and signatures with `Cache-Control: no-cache`, the packages cacheable
  for good, the lock and `.old` files denied); `--install` writes it to the web server's snippet
  folder (`/etc/nginx/snippets/pkgkiln-<repo>.conf`), as root, for the user to include.
- **Order of writes for served repositories**: new package files are copied in before the database
  lists them, and files of removed or replaced packages are deleted only after a grace period
  (default a day), as clients keep using the database they synced last, and would get 404s
  otherwise. `clean` honours it; the state folder is never under the served one.
- **Clients**: `pkgkiln repo use URL --fingerprint FINGERPRINT` adds a served repository to this host:
  fetches its key, checks it against the fingerprint given out of band, adds and locally signs it
  with `pacman-key`, and writes the `[repo]` section with `SigLevel = Required` into pacman.conf
  (or an `Include` file of its own), as root.

Clients only read: a served repository is files over HTTP, and nothing on a client can change it,
nor needs to (the VPN server only installs from the server's repository). Its explicit list, its
reviews and its state stay with the owner, who manages it on its own host.

## Keys and signing

Two concerns, kept apart instead of sharing makepkg's one gpg:

- **Verifying sources**: a keyring the tool owns (`/var/lib/pkgkiln/keyring`), which makepkg always
  runs with as `GNUPGHOME`; the user's keyring is never touched. A key `validpgpkeys` names comes,
  in this order, from the package (`keys/pgp`, which many AUR packages ship too), the keyring as a
  cache, then a keyserver, by the full fingerprint. Fetching is the default (opt-out: `--no-fetch-keys`, `[keys].fetch`):
  the trust anchor is the full fingerprint in `validpgpkeys`, which makepkg checks whatever
  delivered the key, so fetching by full fingerprint (never a short ID) can't bring in another key,
  and brings revocations and new expiry dates with it. Not WKD: it looks a key up by email address,
  which a fingerprint doesn't give. keyserver.ubuntu.com comes before keys.openpgp.org, which
  strips the user IDs of keys whose owner hasn't verified the address, and gpg won't import a key
  without one.
- **Signing**: on by default, opt-out per repository (`sign = false`). Never makepkg's: after a build
  the tool signs the packages it adds, and the database, with `[signing].key` (else gpg's default
  key) from the keyring of the user that owns the repository, as `aur sync -S` and `repo-add --sign`
  do.

## makepkg.conf

Every build runs makepkg with a makepkg.conf the tool writes for it, rather than the system's and
the user's as they are: it sources those first, then sets what the build needs, so the user's
settings (`MAKEFLAGS`, compression, `PACKAGER`) still apply where they don't get in the way.

- `BUILDENV` without `sign`, as signing is the tool's: no more "The key … does not exist in your
  keyring" when makepkg runs with the verifying keyring, and no snippet in the user's makepkg.conf.
- `PKGDEST`, `SRCDEST`, `LOGDEST`, `BUILDDIR` set by the tool: no `SRCDEST` mounted read-only into a
  chroot that a PKGBUILD tries to write into.
- What a target needs, as today in pieces: the sanitisers' flags, Arch Linux ARM's and Arch Linux
  32's settings for cross and native builds, the build's `PACKAGER`.

So the makepkg.conf snippet of CONTRIBUTING.md goes, and a signed repository works the same for
every build path.

## Building

`pkgkiln build` replaces `aur build` and today's `build.py`: a queue in dependency order, built into a
private repository, then added to the target repository.

How, in order of preference:

- **In a clean chroot**, the default (aurutils' is a local build): devtools' `makechrootpkg`,
  `mkarchroot`, `arch-nspawn`, which Arch itself builds with. The chroot has only the package's
  dependencies, so a missing makedepend shows up here rather than on someone else's machine.
- **Locally, as a build user** (`--local`): makepkg on the host, as a dedicated unprivileged user,
  for packages a chroot can't build by design (FUSE mounts, like ttf-ms-win-httpdirfs) or when a
  quick build is enough. The user is a system user of the package (`pkgkiln-build`, from a
  sysusers.d file), or a temporary one (`systemd-run -p DynamicUser=yes`), with a home and build
  folder of its own; the tool installs the dependencies as root through pacman before and removes
  them after (`makepkg -s` would need sudo for the build user, which it shouldn't have).
- **Locally, as the running user** (`--local --as-self`): for those who want it, as makepkg does.
- **Never as root**: refused outright, as makepkg itself refuses, whatever the method; the parts
  that need root (pacman, the chroot tools) go through `$AUR_PACMAN_AUTH` or sudo, as now.
- Targets: x86_64, multilib, testing, aarch64 (cross against Arch Linux ARM, native under QEMU),
  i686 (Arch Linux 32), sanitiser builds: today's code, moved.
- A failure holds back what depends on it and lets the rest go on; the private repository is kept
  for resuming (`--resume`), as now.
- `--dependants` and the codeload fallback for GitHub archives, as now.

## Sync

`pkgkiln sync` replaces `aur sync -u` and `sysupgrade` in one: for every package of the repository it
asks the registries for the current version (local registries first, then the AUR in one RPC
request), and builds what is newer, ours and the AUR's in one queue, ordered by dependencies.

- **Review** before anything is built, see below.
- `--rebuild-all`, `--rebuild NAME…`, `--dependants`: as today, without per-package `aur sync` runs,
  since the queue isolates failures itself.
- `pkgkiln reinstall`: today's command, for the host's pacman.
- `pkgkiln status`: today's `aur-status`, for the AUR's packages of the repository.

### Upstream releases during sync

nvchecker knows of a new release before the AUR does. `sync --upstream` (or `upstream = true` per
registry or package) checks the repository's packages with one nvchecker run, in parallel as
`updates` does today, and upgrades the outdated ones before it builds them, as `pkgkiln-dev
upgrade` does: the new pkgver, the pins, the checksums.

- **In a registry of one's own**: the upgrade happens in the registry's checkout, on a branch of its
  own (`pkgkiln/upgrades`), committed as `upgpkg:` the way the maintainer would, and built from
  there; a build or `check()` that fails reverts that package's commit and reports it. The branch is
  for the maintainer to review, merge and publish: `sync` never pushes, neither to the registry's
  remote nor to the AUR.
- **A package of the AUR**: upgrading it means building a PKGBUILD the AUR doesn't have, so it
  becomes a package of one's own: opt-in per package, it is imported into `local/` of a local
  registry (`pkgkiln-dev local import --from-aur`), upgraded there with a pkgrel below the AUR's
  next release (`0.1`), and goes once the AUR has caught up (`pkgkiln-dev local`), as sqls, termius
  and memstrack did by hand. Its update check comes from the AUR's `.nvchecker.toml` where it has
  one, else from the source's forge (GitHub, GitLab, Codeberg releases or tags), else it needs an
  entry in the registry's `pkgkiln.toml`.
- **What it trusts**: new checksums come from the downloads themselves, so the verification of an
  upgraded source rests on its PGP signature (`validpgpkeys` stays) and the scanners; a package
  without a signature says so in the plan. The review still applies to AUR imports: their first
  build shows the diff of the upgrade, version, pins and checksums.

### VCS packages

aurutils can't tell whether a `-git` package has new commits without running makepkg (`aur srcver`
downloads and runs `pkgver()` for each), so `aur sync -u` never rebuilds them. pkgkiln records, for
each VCS source of a build (`git+…`, `hg+…`, `svn+…`, with its `#branch=`), the revision the build
used, in the repository's state, and compares it with the remote's during `sync`:

- **Cheaply**: `git ls-remote URL REF` (a request, no clone), `hg identify -r BRANCH URL`, `svn info
  --show-item revision URL`, in parallel; only the rarer kinds (`bzr`, `fossil`) fall back to
  `makepkg -o` and `pkgver()`, as `aur srcver` does. Sources pinned to a commit or tag never change
  and aren't checked.
- **A new revision rebuilds the package** in the run's queue, ordered with the others (its dependants
  only with `--dependants`); its new pkgver makes pacman upgrade it, and where `pkgver()` doesn't
  change it, `reinstall` does.
- **Without a recorded revision** (packages built before pkgkiln): the commit in a pkgver like git
  describe's (`….r84.g5b0aa72`) where it matches a git source, else unknown, which rebuilds once;
  `sync --vcs-record` records the remotes' current revisions without building, for a repository
  whose VCS packages are known to be current.
- `status` and the tray list the VCS packages with new commits, like the outdated ones.

### Review

aurutils shows the files of each package in a pager and builds once the pager is closed: there is
no question to answer, so turning a package down means interrupting the whole run, and it shows
the full files again on every run, also of what was read before. pkgkiln's review is a decision
per package, and only about what is new:

- **First, all of them**: `sync` fetches every package of the run, then reviews them one after the
  other, and only then builds. Nothing is built while a review is still open, and a package turned
  down is left out of the run with what depends on it, which the plan says before building.
- **A question, not a pager**: for each package, a key each: `a` approve, `s` skip, `c` commits,
  `d` diff, `f` files, `e` edit, `q` quit. *Approve* records the commit as reviewed; *skip* leaves the package (and what
  depends on it) out of this run, without recording anything, so the next run asks again; *quit*
  ends the run before building anything.
- **Only what is new**: the changes since the reviewed commit, nothing else. A package reviewed
  at its current commit isn't shown at all; one never reviewed shows its files in full, once.
- **By commit, if wanted**: `c` goes through the commits since the reviewed one, oldest
  first, each with its message, author and diff (`git log -p --reverse reviewed..new`, one at a time),
  and can approve up to one of them: the next run then starts after it. The default view is the
  combined diff (`d`), for a quick look; a setting picks either as the default.
- **With what else is known**: the scanners' findings, a change of maintainers on the AUR, a history
  that doesn't descend from the reviewed commit, a quarantined name: all of them above the diff,
  and the last three make approval require typing the package's name, not a key.
- **Unattended**: without a terminal, `sync` builds only what is reviewed at its current commit, and
  reports the rest for the next interactive run (and the tray), instead of building it unreviewed.
  `--no-review` exists, for a run the user vouches for, and is never what a timer uses.
- Local registries aren't reviewed here: their changes come in through git, which the maintainer
  reviews as commits. A registry of someone else's (a collaborator's) can opt in, per registry.

The reviewed commits are part of the repository's state, so a second host using the same
registries reviews for itself.

## Folders

aurutils keeps the AUR's clones and the builds in one cache folder, so dropping the builds, which
are large and worthless after the build, takes the clones too, and with them the reviewed history the
next diff needs. pkgkiln keeps each kind where its lifetime belongs, after the XDG directories (for
the running user) and the FHS (for a system-wide setup):

| What | Kept | User | System |
| --- | --- | --- | --- |
| AUR clones | for good, diffs need them | `$XDG_DATA_HOME/pkgkiln/aur` | `/var/lib/pkgkiln/aur` |
| Repositories' state | for good | `$XDG_STATE_HOME/pkgkiln/repos` | `/var/lib/pkgkiln/repos` |
| Keyring | for good | `$XDG_DATA_HOME/pkgkiln/keyring` | `/var/lib/pkgkiln/keyring` |
| Downloaded sources | while useful, `SRCDEST` | `$XDG_CACHE_HOME/pkgkiln/sources` | `/var/cache/pkgkiln/sources` |
| Builds, private repositories | until done, resumable | `$XDG_CACHE_HOME/pkgkiln/builds` | `/var/cache/pkgkiln/builds` |
| Chroots | rebuilt at will | — | `/var/lib/pkgkiln/chroot` |

`pkgkiln clean` empties the caches by kind (`--builds`, the default; `--sources`, by age or all),
never the clones, the state or the keyring; `pkgkiln clean --clones NAME…` drops the clones of
packages no repository has any more, which the timer can do too.

## Scanning

`sync` and `build` can run scanners at two points, each optional, configured per repository, and
off for local registries unless asked (we write those):

- **The PKGBUILD and its files, before the review**: aur-scanner (`aur-scan`, AUR), on a copy of
  only what git tracks at the commit to review (`git archive`), never on the clone's folder: a folder
  something was built in makes it report the build's leftovers (`.BUILDINFO` listing `linux-zen`
  matches its browser-profile rule, a test runner's `LD_PRELOAD` its injection rule), while the
  tracked files of the same packages scan clean. Against the reviewed commit, `aur-scan diff` shows
  the findings that appeared and the structural changes (new sources, install scripts, functions),
  which the review shows next to the diff. Findings at or above a severity (default `high`) stop the
  package unless the review accepts them, by their code, for that commit only.
- **The downloaded sources and the built packages**: ClamAV, through `clamdscan` when `clamd` runs,
  else `clamscan`, after the download and before `prepare()`, and on the package files before they
  are added. A hit stops the package and keeps the file for inspection. Its signatures catch little
  that targets Linux, but it costs little and catches the known samples that are sometimes bundled
  in archives (prebuilt binaries, Windows installers that `-bin` packages unpack).

Scanners only add to the review, they don't replace it: aur-scanner's rules are heuristics, and the
review of the diff stays the step that decides. Its JSON output (`--format json`) is what pkgkiln
reads; its own pacman hook (`aur-scan-hook`) stays the user's choice, as a second line on install.

## Packages moving between Arch Linux and the AUR

A name can change hands: a package moves from the AUR into Arch Linux's repositories, or Arch drops
one, often to the AUR. pkgkiln keeps, per host, the names Arch's repositories have had (each `sync`
records the sync databases' names with the date, through pyalpm), so it knows which way a name went.

**Into Arch's repositories.** A package of a repository of ours that Arch's repositories now have:

- Taken from the AUR: `sync` stops building it and says so, as pacman installs Arch's anyway when
  its repository comes first in pacman.conf, and would otherwise install ours by a higher version.
  `pkgkiln remove` takes it out, and the explicit mark moves to the host (it is pacman's then).
- In `local/` of a registry: it belongs in `overrides/` now (as CONTRIBUTING.md says), which
  `sync` reports, and the registry's maintainer moves it with `pkgkiln-dev overrides adopt NAME`
  (see [Moving packages between local/ and overrides/](#moving-packages-between-local-and-overrides));
  an override is the one case where building Arch's name is the point.

**Out of Arch's repositories.** The dangerous direction: the name is free on the AUR for anyone,
and whoever takes it first gets installed by everyone whose system has the package, or depends on
the name. pkgkiln never resolves such a name to the AUR on its own:

- A name that left Arch's repositories within a configured time (default: always) and is on the AUR
  is *quarantined*: `sync`, `add` and the resolver refuse it, and `status` and the tray name it, with
  when Arch had it last, when the AUR's package was first submitted, by whom, and its maintainers.
- `pkgkiln trust NAME` lifts it, after a review of the AUR's package from its first commit, not a
  diff: there is no reviewed commit to compare with. A hint helps tell the usual case (an Arch
  packager moving it to the AUR themselves) from a stranger: whether the AUR's first commit came
  within days of the drop, and whether its submitter matches the `Packager` of Arch's last build,
  which the host's local database or the package cache has.
- Installed packages that no repository has any more (`pacman -Qm`) are listed as well, as they no
  longer get updates; adopting one from the AUR goes through the same quarantine.
- The safe first step for a dropped package is not the AUR at all: `pkgkiln-dev local import NAME`
  takes Arch's last packaging into `local/` of a registry, from Arch's packaging repository, where
  its history and its packagers are known. The registry then shadows the name, so the AUR's package
  is never considered, and its review can come later, or never.
- An override of a package Arch dropped belongs in `local/` now, which `sync` reports as well.

**Takeovers on the AUR.** The same risk without Arch: a package of the repository changes hands on
the AUR (orphaned and adopted, a new co-maintainer), or its history is replaced (deleted and
submitted again). `sync` compares the maintainers with those of the reviewed commit, and requires a
full review instead of a diff when they changed, or when the new commit doesn't descend from the
reviewed one.

## Searching and looking up

`pkgkiln search` searches everywhere a package can come from, in one list, so it's clear where to get
what: Arch Linux's repositories as pacman.conf lists them (through pyalpm, as `pacman -Ss`), the
local registries, and the AUR (its RPC, as `aur search`). Each result names its source and version,
whether it's installed, and whether a repository of ours has it:

```text
extra/tree-sitter-cli 0.26.3-1 [installed]
    Parser generator tool for tree-sitter
ours/tree-sitter-sql 0.3.13-0.1 [aur: 0.3.11-1, orphaned] [in aur]
    SQL grammar for tree-sitter
aur/tree-sitter-sql-git r512.1c2a3b4-1
    SQL grammar for tree-sitter (git)
```

A name in Arch's repositories comes first, as pacman would install it; an AUR package that Arch
has as well is marked, as building it would replace Arch's. Like `aur search`, it searches by name
and description by default, or by maintainer, dependency and the other fields of the RPC (`--by`).

`pkgkiln info NAME…` shows a package from wherever it resolves, with the others that have it.

## The commands of aurutils

Every aurutils command, and where it goes:

| aurutils | pkgkiln | Notes |
| --- | --- | --- |
| `aur search` | `search` | Arch's repositories, local registries and the AUR in one list |
| `aur query` | `info`, and the library's RPC client | |
| `aur fetch` | `fetch` | Into the cache of AUR clones, or a folder; through the GitHub mirror if configured |
| `aur depends` | `depends [--reverse]` | Against all registries, provides and versions through pyalpm |
| `aur graph` | `depends --graph` | The same graph, as DOT |
| `aur repo` | `repo list`, `repo upgrades`, `repo explicit`… | |
| `aur repo-filter` | the resolver | Which dependencies Arch's repositories satisfy, through pyalpm |
| `aur vercmp` | `outdated` | The repository against the registries, ours and the AUR's |
| `aur srcver` | `outdated --vcs` | The versions of VCS packages, from `makepkg --printsrcinfo` after a fetch |
| `aur view` | the review step of `sync` | The diff since the reviewed commit, in `$PAGER`, or `$EDITOR` with `--edit` |
| `aur build` | `build` | |
| `aur chroot` | `build`, and `chroot update|shell|clean` | Our chroots, the targets' roots included |
| `aur sync` | `sync`, `add` | |
| `aur pkglist` | the search's offline mode | The AUR's metadata archive as a cache, for `search --offline` and completion |
| `aur format` | `--format`, `--json` | On the listing commands, instead of a command of its own |
| (aurpublish) | `publish` | |

## Publishing and the monorepo: pkgkiln-dev

What maintainers of a registry need, and those who only consume one don't, is a second executable,
`pkgkiln-dev`, which works on the registry checkout it is run in, as `./pkgkiln-dev` does today:

- `pkgkiln-dev publish pull|push|adopt|move`: today's `aur.py`, with `git subtree split` and the
  push over SSH done directly, without aurpublish.
- The upkeep of the registry: `check` and the git hooks, `updates`/`upgrade`/`pins`, `upstream`,
  `keys`, `maintainers`, `watches`, `local`, `overrides`, `sync-templates`.
- The tray and its timer, on top of the state the checks write.

Two executables rather than one command tree, as their users, their dependencies and where they
work differ: `pkgkiln` works on the configured registries and repositories from anywhere, and needs
Python, pyalpm, git and devtools; `pkgkiln-dev` works on a checkout, and needs the tools its checks
run (nvchecker, prek, shellcheck, shfmt, reuse, ruff, …). Mixing both in one tree is what put `sysupgrade` next to `pins`
today. `pkgkiln dev …` dispatches to `pkgkiln-dev …` as git does to `git-<command>`, and says which
package to install when it's missing; the git hooks call `pkgkiln-dev` directly.

### Moving packages between local/ and overrides/

Which folder a package belongs in follows what it replaces (CONTRIBUTING.md): an override replaces a
package of Arch Linux's repositories, a package of `local/` one that isn't there. When Arch adds or
drops a package, ours has to move, which `status`, the tray and `sync` report, and the dev tool does,
keeping the package's history either way:

- **Arch drops it: `pkgkiln-dev local import NAME`** for a package we don't have yet. It imports
  Arch's packaging repository of the pkgbase at its last commit as a subtree in `local/NAME`, as
  `overrides add` does in `overrides/`, adds the files of the registry's template, the README row and
  a pkgrel below the next release of what it replaces (the AUR's package, if there is one, else
  `-1` as it is), and leaves the conventions' changes (Maintainer lines, checksums, the header) as a
  commit to review, not committed.
- **Arch drops one of our overrides: `pkgkiln-dev overrides drop NAME`** moves `overrides/NAME` to
  `local/NAME` with `git mv`, keeping the subtree's history, then brings it to the conventions of
  `local/` (template files, `# upstream:` directives for its patches, the pkgrel scheme against the
  AUR's package if one appeared), and moves its README row, as one commit.
- **Arch adds one of `local/`: `pkgkiln-dev overrides adopt NAME`** imports Arch's packaging as a
  subtree in `overrides/NAME`, and compares it with ours: if ours adds nothing Arch's doesn't have
  (same sources, no patches of ours), `local/NAME` simply goes, as Arch has caught up; otherwise its
  patches are copied over and the differences of the PKGBUILD shown, to carry over in Arch's style,
  before `local/NAME` goes. Either way as reviewable commits: the import, then our changes.
- **What it replaces catches up** (the AUR's package for `local/`, Arch's next release for an
  override): `local remove` and `overrides remove`, as today.

## Plugins

What only some packages need moves into plugins, through a small interface. A plugin is either part
of the tool (shipped with it, enabled per registry), or loaded from a registry's `plugins/` folder for
what is that registry's own.

- `dependency_aliases(options)`: names a build redirects (today's `--dotnet-bin`/`--nuget-bin`),
  with packages to preinstall into the chroot, and build options that turn them on.
- `pin_resolvers()`: extra resolvers for `pins --online`/`upgrade` (NuGet, VMR, Arcade build IDs).
- `refuse(target, packages)`: a target a package can't build for (.NET on i686).

### .NET, as a plugin of the tool

Our .NET scheme isn't specific to our packages: every .NET package on the AUR faces the same
questions (NuGet downloads during the build, Microsoft's binaries next to Arch's source-built
.NET, ReadyToRun with the right crossgen2, which SDK), and most of them answer them badly or not at
all. So the .NET plugin becomes a general one, shipped with the tool, that any registry enables:

- **Selectors**: `dotnet-build-deps-<version>` and its `-bin` twin as the choice between Arch's
  source-built .NET with its artifacts and Microsoft's .NET with nuget.org, and the dependency
  aliasing that makes a build use one consistently (today's `--dotnet-bin`, `--nuget-bin`).
- **Offline NuGet feeds**: source-built packages installed as local feeds, one per build of .NET,
  and the `nuget.config` a build generates from what is installed (package source mapping).
- **PKGBUILD helpers**: `_dotnet_env`, `_check_prebuilt`, the crossgen2 targets for ReadyToRun on
  `arch-x64`, as a file the plugin installs (`/usr/share/pkgkiln/dotnet/helpers.sh`) for PKGBUILDs to
  source, instead of a copy in each, with the bats tests that cover them.
- **Pins**: the NuGet, VMR and Arcade resolvers of `pins --online`/`upgrade`.
- **Refusing** targets .NET doesn't build for (i686).

What stays ours: our libraries' packages (`powershell-build-deps`…) and the build groups.

Registry configuration in `pkgkiln.toml` at its root: identity (our `[us]` of `maintainers.toml`),
README sections, build groups (today's `powershell-core`/`powershell-full`), watches.

## Package and code

- One Python library with `pyproject.toml` and two entry points, `pkgkiln` and `pkgkiln-dev`,
  modules by concern: `config`, `registry` (local, AUR),
  `resolve`, `repo`, `keys`, `build` (chroots, targets), `sync`, `publish`, `dev` (checks, hooks,
  pins, upstream…), `tray`, `cli` (today's command table, help, completions, man pages).
- One package with both executables: Python, pyalpm, git and devtools as its dependencies, and
  the tools of `pkgkiln-dev`'s checks (pacman-contrib for `updpkgsums`, nvchecker, prek, the
  linters) as optional ones, as each command checks for the tools it needs and names their packages
  already; no aurutils, no aurpublish.
- Packaged in this repository (`local/` until it is ready for the AUR), so hosts install it like
  any package; `./aur-packages` stayed as a wrapper over it during the move, and became `./pkgkiln-dev`.

## Order of work

Each step keeps the tests passing and the current commands working:

1. Draw the boundaries in place: `pkgkiln.toml` for what is now hard-coded (identity, sections, build
   groups), the plugin interface with the .NET code moved behind it.
2. Make the code a package (`pyproject.toml`, entry points), `./aur-packages` a wrapper.
3. The repository module: the database writer (tested against `repo-add`'s output, under its
   lock), state file, explicit/asdeps, autoremove, clean, keys and signing apart; import the
   explicit list from the installed packages once; `publish` and `use` for served repositories.
4. Registries and resolving over pyalpm; `fetch`/`info`/`depends`.
5. Sync with review, replacing `aur sync` and `sysupgrade`; then `build` without `aur build`.
6. Publishing to the AUR without aurpublish.
7. Rename, document, package; drop the wrapper: `sysupgrade` and `unneeded` dropped for `sync` and
   `repo autoremove`, the commands split into `pkgkiln` and `pkgkiln-dev`, `aur_packages/` renamed
   `pkgkiln/` and `./aur-packages` `./pkgkiln-dev`, at once, without aliases.

## Name

pkgkiln: packages fired from their sources. `kiln` itself is taken (an AUR package and a PyPI
project); `pkgkiln` is free in Arch's repositories, the AUR, PyPI and as a command. It avoids a
`pac` prefix, which suggests a tool of pacman's own, and an `aur` one, which undersells the system
repository and Arch's repositories in search.

## Open questions

None left. Steps 1 to 7 are done; what's left is switching the hosts over to the new names.
