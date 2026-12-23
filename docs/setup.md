# Setting up pkgkiln

pkgkiln builds packages from registries of PKGBUILDs, a checkout like this one and then the [AUR](https://aur.archlinux.org/), in clean chroots, and keeps them in a local pacman repository. This guide sets it up on a fresh Arch Linux system. All of it is done once per machine that builds; machines that only install from it need [much less](#other-machines).

What you get:

- `pkgkiln sync` upgrades everything in the repository: it shows you what changed in each AUR package before anything is built, builds in a clean chroot, rebuilds what an update of Arch Linux broke, and signs the packages with your key.
- The repository belongs to root. A build user of its own, `pkgkiln`, fetches and builds, so an AUR package's code never runs as you, and only you can publish what it built.
- pacman installs the packages like any others.

## 1. Install pkgkiln

It isn't on the AUR. Build it once by hand, later it upgrades itself with everything else:

```bash
sudo pacman -Syu --needed base-devel git
```

```bash
git clone https://github.com/ChrisTX/aur-packages.git ~/aur-packages
```

```bash
cd ~/aur-packages/packages/local/pkgkiln-git && makepkg -si
```

For the review of AUR packages, `fzf`, `bat`, `git-delta` and `pacman-contrib` are worth having too: a list of the changed files, colours, and edits that update the checksums.

pkgkiln works on the checkout of the current directory. To use it from anywhere, name the checkout in your shell's configuration (`~/.zshrc`, `~/.bashrc`):

```bash
export PKGKILN_HOME=~/aur-packages
```

## 2. A key to sign with

Every package is signed by the person who publishes it, so you need a GnuPG key. If you have none yet:

```bash
gpg --full-generate-key
```

With several keys, say which one in `~/.config/pacman/makepkg.conf`:

```bash
GPGKEY="<fingerprint>"
```

## 3. Create the repository

One command creates the local repository, which will hold everything you build:

```bash
pkgkiln repo init
```

```bash
sudo pacman -Syu
```

It is called `pkgkiln` and lies in `/var/lib/pkgkiln-repo`, unless you say otherwise with `--name` and `--folder`. The command writes its section to `/etc/pacman.d/pkgkiln-pkgkiln.conf` and includes that in `/etc/pacman.conf`, above the other repositories, so its packages win over Arch Linux's of the same name. It also gets a key of its own, which signs its database; you become the first one who may publish packages, and pacman trusts both keys.

There is nothing else to add. The packages of this checkout and the AUR aren't pacman repositories but the sources pkgkiln builds from: it looks for a package in the checkout first, then on the AUR, and puts what it built into this one repository.

Don't add the folder to pacman's `CacheDir`: cleaning pacman's cache would delete the repository's packages.

## 4. Add packages

Name them to `up`, from this checkout or from the AUR. They're reviewed, built with what they need, signed, published and installed with an upgrade of the system, and later runs keep them up to date:

```bash
pkgkiln up powershell yay
```

The first build takes a while longer, as it creates the chroot. `pkgkiln up -n powershell yay` only shows what a run would do.

Coming from another AUR helper, name the packages it installed; `pacman -Qmq` lists those that no repository has.

## Every day

One command upgrades the repository and then the system:

```bash
pkgkiln up
```

At its end, it says whether the computer needs a restart for a new kernel, and lists the services that still run on files from before the upgrade, to restart those you choose (`1 3-5`, `openssl` for those that package is behind, `^2` for all but the second, `a` for all, nothing for none). Each is listed with the upgrades behind it, those with only a new package release of the same version last. Services that have failed come first. `pkgkiln up -c` only does that.

To add a package, name it: `pkgkiln up devtools` builds it into the repository and installs it with the upgrade. `pkgkiln sync devtools` only does the former, e.g. for other machines that use the repository.

| Command | What it does |
| --- | --- |
| `pkgkiln search TERM` | search Arch Linux's repositories, this checkout and the AUR at once |
| `pkgkiln sync` | build and publish what's due, without upgrading the system |
| `pkgkiln sync NAME` | add a package, or upgrade only that one |
| `pkgkiln status` | what there is to do: updates, reviews, rebuilds |
| `pkgkiln aur-status` | AUR packages that are orphaned, out of date or gone |
| `pkgkiln repo list` | the packages, and which of them you asked for |
| `pkgkiln repo asdeps NAME` | you don't need this one for its own sake any more |
| `pkgkiln repo autoremove` | take out what nothing you asked for needs |

`pkgkiln help` lists them all, and each has a man page, e.g. `man pkgkiln-sync`.

## Optional

**Build ahead of time.** A timer has the build user build every six hours what needs no review, so your next `sync` only has to review the rest and publish. After the first `sync`:

```bash
sudo systemctl enable --now pkgkiln-prepare@ours.timer
```

`ours` is the registry's name in `pkgkiln.toml`. `journalctl -e -t pkgkiln` shows its output; with `-u`, what the build containers print is missing, as systemd files it under units of their own. A package that fails is tried again after a day, then less often, up to once a week, or at once when there's something new about it; your own `sync` always tries it.

**A tray icon** that shows when there's something to do, in Plasma and other desktops with StatusNotifierItem (needs `python-gobject`):

```bash
pkgkiln tray install
```

**Shell completions** come with the package for bash, zsh and fish.

## Other machines

If others may use your repository, give it a name of its own first, e.g. `pkgkiln repo migrate --name yourname`: `pkgkiln` is everyone's default, and pacman can't use two repositories of the same name. The examples below keep `pkgkiln`.

A machine that only installs packages doesn't need pkgkiln, which would bring devtools and a build user along. On the one that builds, serve the repository's folder with a web server, and tell pkgkiln its address, which writes the keys and the configuration for the clients next to the database:

```bash
pkgkiln repo publish --url https://example.org/pkgkiln
```

`--web nginx` or `--web caddy` prints a matching configuration of the web server. The command also prints the steps for the other machines, with your address and the fingerprints of your keys. There, fetch the keys and add them to pacman's keyring:

```bash
curl -fO https://example.org/pkgkiln/pkgkiln.asc
```

```bash
sudo pacman-key --add pkgkiln.asc
```

Then trust each of them, the repository's key, which signs the database, and those of its signers, which sign the packages. Take the fingerprints from the machine that builds, not from the download: that's what makes a swapped file harmless.

```bash
sudo pacman-key --lsign-key FINGERPRINT
```

Add the repository to `/etc/pacman.conf`, directly above `[core]` or whichever repository comes first, and upgrade with `sudo pacman -Syu`:

```ini
[pkgkiln]
SigLevel = Required
Server = https://example.org/pkgkiln
```

Keys expire. Once you have extended yours, `pkgkiln repo signers add` updates the repository's copy and the published file, and the other machines need the first two commands again.

Where pkgkiln is installed anyway, `repo use` does all of this, with the repository's fingerprint only, the first line of `pkgkiln repo signers list` on the machine that builds. It writes the section to `/etc/pacman.d/pkgkiln-pkgkiln.conf` and includes that in `/etc/pacman.conf` (`-n` shows it first):

```bash
pkgkiln repo use --name pkgkiln --url https://example.org/pkgkiln \
  --fingerprint FINGERPRINT
```

The order matters: pacman takes a package from the first repository that has it, whatever the versions. Below `[core]` and `[extra]`, a changed build of one of Arch Linux's packages would never be installed. The section, or the line that includes it, also has to stay below the settings of `[options]`: what follows it belongs to our repository, up to the next section.

## Your own packages

`sync` builds the packages of this checkout as well as the AUR's. For packages of your own, fork this repository: pkgkiln runs from the checkout it works on, so a registry has its code too. Put your PKGBUILDs in `packages/local/NAME/`, and your fork's address in `pkgkiln.toml`, where the build user clones it from:

```toml
[registry]
name = "ours"
remote = "https://github.com/you/aur-packages.git"
```

It builds what is pushed there, not what is only in your checkout.

## When something goes wrong

- **A build failed:** the others go on, and what could be built is published. The next `sync` tries the failed one again.
- **An AUR package needs a fix:** `pkgkiln sync --review NAME` shows it again, and `e` opens a shell in its files. Your change is kept and applied to later builds.
- **"Another run is using the repository":** a second run waits for the first, e.g. the timer's.
- **A machine that used aurutils:** `pkgkiln repo migrate` takes its repository over, state, packages and signatures included, and `--name` renames it.

How it all works, and why, is in [the design](design/library.md); the details of each command in [CONTRIBUTING.md](../CONTRIBUTING.md#installing-them-with-aurutils).
