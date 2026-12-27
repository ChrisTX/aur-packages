"""The repo commands: the explicit packages of the system's aurutils repository, and taking out what
nothing explicit needs (docs/design/library.md, step 3).

Like pacman's install reasons: a package is explicit when asked for, else only needed by others;
autoremove takes out what no explicit package needs, to run or to build, with its files, through the
database writer of repodb under repo-add's lock, signed like the database.
"""

import base64
import pwd
import re
import socket
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from pkgkiln import commit, overrides, pacmanconf, repodb, repokeys, signing, style
from pkgkiln import system as system_side
from pkgkiln.build import BuildError, SystemRepo, as_root, install_as_root, local_repositories
from pkgkiln.repostate import RepoState
from pkgkiln.search import installed_versions
from pkgkiln.unneeded import Entry, installed_packages, read_database

# What repo init calls a new repository
DEFAULT_NAME = "pkgkiln"


def known(names: Sequence[str], packages: set[str], repository: str) -> bool:
    """Whether every name is a package of the repository; says which aren't."""
    unknown = sorted(set(names) - packages)
    if unknown:
        print(f"Not in {repository}: {' '.join(unknown)}", file=sys.stderr)
    return not unknown


def run_list(explicit_only: bool, unneeded_only: bool) -> int:
    """The packages of the repository, each with its reason: explicit, or needed by others, or only
    installed on this host, which keeps them as well, or unneeded (what autoremove takes out). A table on a terminal, else a line for each, for scripts."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    state = RepoState.load(system.name)
    unneeded = set(state.unneeded(entries, installed_packages())) if state.explicit else set()
    kept = set(kept_installed(state, entries)) if state.explicit else set()
    listed = {}
    for name in sorted(entries):
        if name in state.explicit:
            reason = "explicit"
        elif name in unneeded:
            reason = "unneeded"
        else:
            reason = "installed" if name in kept else "dependency"
        if (explicit_only and reason != "explicit") or (unneeded_only and reason != "unneeded"):
            continue
        listed[name] = reason
    if sys.stdout.isatty():
        print_table(entries, listed, installed_versions())
    else:
        for name, reason in listed.items():
            print(f"{name} {entries[name].version} ({reason})")
    if not state.explicit:
        print(
            f"{system.name} has no explicit packages yet: repo explicit --from-installed marks the "
            "installed ones, repo explicit NAME… others",
            file=sys.stderr,
        )
    return 0


REASON_STYLES = {
    "explicit": style.BOLD,
    "dependency": style.DIM,
    "installed": style.WARNING,
    "unneeded": style.WARNING,
}


def kept_installed(state: RepoState, entries: dict[str, Entry]) -> list[str]:
    """The packages nothing explicit needs that are installed on this host: without an entry in the
    repository, pacman would never upgrade them again."""
    return sorted(set(state.unneeded(entries)) & installed_packages())


def print_table(entries: dict[str, Entry], listed: dict[str, str], installed: dict[str, str]) -> None:
    """The packages as a table: name, version, the version installed here, reason. A debug package
    goes with the one it belongs to, where that is listed for the same reason."""
    folded = {
        name
        for name in listed
        if entries[name].debug and listed.get(entries[name].base) in (listed[name], "explicit")
    }
    rows = []
    for name, reason in listed.items():
        if name in folded:
            continue
        version, here = entries[name].version, installed.get(name, "")
        rows.append(
            (
                (name, REASON_STYLES[reason]),
                (version, ""),
                ("yes", style.GOOD)
                if here == version
                else (here or "-", style.WARNING if here else style.DIM),
                (reason, REASON_STYLES[reason]),
            )
        )
    header = ("Package", "Version", "Installed", "Reason")
    widths = [
        max(len(title), *(len(row[i][0]) for row in rows)) if rows else 0 for i, title in enumerate(header)
    ]
    if rows:
        print(
            style.paint(
                "  ".join(t.ljust(w) for t, w in zip(header, widths, strict=True)).rstrip(), style.KEY
            )
        )
    for row in rows:
        cells = [
            style.paint(text, code) + " " * (width - len(text)) if code else text.ljust(width)
            for (text, code), width in zip(row, widths, strict=True)
        ]
        print("  ".join(cells).rstrip())
    counts = [
        f"{count} {reason}" for reason in REASON_STYLES if (count := sum(r[3][0] == reason for r in rows))
    ]
    if folded:
        counts.append(f"{len(folded)} debug packages (not shown)")
    print(style.paint(f"{len(listed)} packages: {', '.join(counts)}" if listed else "No packages", style.DIM))


def run_mark(names: Sequence[str], explicit: bool, from_installed: bool = False) -> int:
    """Mark packages as explicit (with from_installed, those installed on this host) or as needed by
    others only."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    if not names and not from_installed:
        print("pkgkiln repo: expected packages", file=sys.stderr)
        return 2
    if not known(names, set(entries), system.name):
        return 1
    chosen = sorted(set(names) | (installed_packages() & set(entries) if from_installed else set()))
    change = (
        commit.Change(system.name, explicit=chosen)
        if explicit
        else commit.Change(system.name, dependency=chosen)
    )
    commit.commit(change, system)
    state = RepoState.load(system.name)
    reason = "explicit" if explicit else "only needed by others"
    print(
        f"Marked {len(chosen)} packages of {system.name} {reason} ({len(state.explicit)} explicit)",
        file=sys.stderr,
    )
    return 0


def run_autoremove(dry_run: bool) -> int:
    """Take out the packages of the repository that no explicit package needs, with their files. Not
    those installed on this host, nor what they need: they may just not be marked."""
    system = SystemRepo.find()
    state = RepoState.load(system.name)
    if not state.explicit:
        # Without an explicit list nothing is needed, and everything not installed here would go
        print(
            f"{system.name} has no explicit packages yet, autoremove would take out everything: "
            "repo explicit --from-installed marks the installed ones first",
            file=sys.stderr,
        )
        return 1
    entries = read_database(system.db)
    names = state.unneeded(entries, installed_packages())
    if kept := kept_installed(state, entries):
        print(
            f"Keeping {len(kept)} packages installed here that aren't explicit, with what they need: "
            f"{' '.join(kept)} (repo explicit --from-installed marks them)",
            file=sys.stderr,
        )
    if not names:
        print(f"Every package of {system.name} is needed", file=sys.stderr)
        return 0
    for name in names:
        entry = entries[name]
        print(f"{name} {entry.version}" + (" (debug package)" if entry.debug else ""))
    if dry_run:
        return 0
    try:
        system.remove(names, system.signed())
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    print(
        f"Removed {len(names)} packages from {system.name}, pacman -Syu syncs its database",
        file=sys.stderr,
    )
    return 0


def run_clean() -> int:
    """Delete the package files the database doesn't list, older than it (SystemRepo.remove_unlisted)."""
    system = SystemRepo.find()
    removed = system.remove_unlisted()
    # For one that belongs to root, root's side did it and said how many
    if not removed and not system_side.system_repository(system.name):
        print(f"{system.name}'s folder has no files its database doesn't list", file=sys.stderr)
    return 0


# The web servers repo publish writes a snippet for: a location for the repository's folder, with
# the databases never cached and the packages cached for good, and the lock and .old files denied
WEB_TEMPLATES = {
    "nginx": """\
# The repository {name}, served by nginx: include this in the server block of {host}
# (include /etc/nginx/snippets/pkgkiln-{name}.conf;)
location {path}/ {{
    alias {root}/;
    autoindex on;
    autoindex_exact_size off;
    location ~ \\.(lck|old|old\\.sig)$ {{
        deny all;
    }}
    location ~ \\.(db|files)(\\.tar(\\.[a-z0-9]+)?)?(\\.sig)?$ {{
        add_header Cache-Control "no-cache";
    }}
    location ~ \\.pkg\\.tar(\\.[a-z0-9]+)?(\\.sig)?$ {{
        add_header Cache-Control "public, max-age=31536000, immutable";
    }}
}}
""",
    "caddy": """\
# The repository {name}, served by Caddy: import this in the site block of {host}
# (import /etc/caddy/snippets/pkgkiln-{name}.caddy)
handle_path {path}/* {{
    root * {root}
    @hidden path_regexp \\.(lck|old|old\\.sig)$
    respond @hidden 403
    @database path_regexp \\.(db|files)(\\.tar(\\.[a-z0-9]+)?)?(\\.sig)?$
    header @database Cache-Control "no-cache"
    @package path_regexp \\.pkg\\.tar(\\.[a-z0-9]+)?(\\.sig)?$
    header @package Cache-Control "public, max-age=31536000, immutable"
    file_server browse
}}
""",
}

SNIPPET_FOLDERS = {"nginx": Path("/etc/nginx/snippets"), "caddy": Path("/etc/caddy/snippets")}


def pacman_section(name: str, url: str) -> str:
    """The pacman.conf section of a served repository, for its clients."""
    return pacmanconf.section(name, url)


def client_steps(name: str, url: str, trusted: Sequence[str]) -> str:
    """How another machine uses a served repository without pkgkiln, with pacman's own tools: the same
    as repo use does. The keys are signed by their full fingerprint, so one that somebody swapped in
    the download isn't trusted, and the section is to be pasted rather than fetched, as its SigLevel
    decides whether any of that counts."""
    keys = [f"curl -fO {url}/{name}.asc", f"sudo pacman-key --add {name}.asc"]
    keys += [f"sudo pacman-key --lsign-key {fingerprint}" for fingerprint in trusted]
    return (
        "On another machine, trust its keys (the first two again whenever one was renewed):\n\n"
        + "".join(f"  {command}\n" for command in keys)
        + "\nadd this to /etc/pacman.conf, directly above the first repository, [core] usually:\n\n"
        + "".join(f"  {line}\n" for line in pacman_section(name, url).splitlines())
        + "\nthen: sudo pacman -Syu\n"
    )


def web_snippet(server: str, name: str, url: str, root: Path) -> str:
    """The configuration snippet of a web server for the repository's folder at its URL."""
    parsed = urllib.parse.urlsplit(url)
    return WEB_TEMPLATES[server].format(
        name=name, host=parsed.hostname or "the host", path=parsed.path.rstrip("/"), root=root
    )


def run_init(user_id: str, name: str = "", folder: str = "") -> int:
    """Create the repository, where pacman.conf has none yet or not the one named, or give the one it
    has a key of its own, which signs its database from now on; the person running it is its first
    signer, with their own key."""
    local = local_repositories()
    creates = name not in local if name else not local
    if creates:
        name = name or DEFAULT_NAME
        system = commit.new_repository(name, Path(folder or f"/var/lib/{name}-repo"))
    elif folder:
        print(f"{name or ' '.join(local)} exists: repo migrate --folder moves it", file=sys.stderr)
        return 1
    else:
        system = SystemRepo.find(name or None)
    state = RepoState.load(system.name)
    own = signing.fingerprint()
    if not own:
        print(
            "Your keyring has no secret key to sign packages with: create one, or set GPGKEY", file=sys.stderr
        )
        return 1
    change = commit.Change(
        system.name,
        create_key=user_id or f"{system.name} repository (pkgkiln) on {socket.gethostname()}",
        signers_add={own: signing.public_key(own)} if own not in state.signers else {},
        create=str(system.root) if creates else "",
    )
    if creates:
        print(f"Creating the repository {system.name} in {system.root}", file=sys.stderr)
    try:
        commit.commit(change, system)
    except subprocess.CalledProcessError as error:
        return error.returncode  # root's side has said why
    except (BuildError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    state = RepoState.load(system.name)
    print(
        f"{system.name} has the key {state.key or '(signed by root through sudo)'}, which signs its "
        f"database; signers: {' '.join(state.signers) or own}",
        file=sys.stderr,
    )
    if creates:
        print("sudo pacman -Syu fetches its database, pkgkiln sync NAME... adds packages", file=sys.stderr)
    return 0


def run_migrate(owners_state: str, user_id: str, dry_run: bool, name: str = "", folder: str = "") -> int:
    """Move the repository from its owning user to root (docs/design/library.md, Who owns what): its
    state to /var/lib/pkgkiln/repos, its folder to root, a key of its own, and you as its first
    signer; one change, through sudo pkgkiln repo commit. With name and folder, it gets those too, or
    only them if it belongs to root already."""
    system = SystemRepo.find()
    if name or folder:
        print(
            f"Renaming {system.name} ({system.root}) to {name or system.name} ({folder or system.root}): its "
            "database, its state and its section of pacman.conf.",
            file=sys.stderr,
        )
    if system_side.system_repository(system.name) and (name or folder):
        if dry_run:
            return 0
        try:
            commit.commit(commit.Change(system.name, rename=name, folder=folder), system)
        except subprocess.CalledProcessError as error:
            return error.returncode  # root's side has said why
        print("pacman -Syu fetches its database under the new name", file=sys.stderr)
        return 0
    if system_side.system_repository(system.name):
        print(f"{system.name} belongs to root already", file=sys.stderr)
        return 1
    owner = system.root.owner()
    owners_folder = (
        Path(owners_state)
        if owners_state
        else Path(pwd.getpwnam(owner).pw_dir) / ".local" / "state" / "pkgkiln" / "repos" / system.name
    )
    own = signing.fingerprint()
    if not own:
        print(
            "Your keyring has no secret key to sign packages with: create one, or set GPGKEY", file=sys.stderr
        )
        return 1
    signers = {own: signing.public_key(own)}
    # The key the repository was signed with so far, its packages included, from the owner's keyring
    previous = owners_signing_key(system, owner)
    if previous is not None:
        signers.setdefault(previous[0], previous[1])
    from_owner = f" (the key {owner} signed it with)" if previous is not None and previous[0] != own else ""
    print(
        f"Moving {system.name} ({system.root}, {owner}'s) to root: its state from {owners_folder} to "
        f"{system_side.SYSTEM_STATE / system.name}, its folder to root, a key of its own that signs its "
        f"database from now on, and as its signers {' and '.join(signers)}{from_owner}.",
        file=sys.stderr,
    )
    if dry_run:
        return 0
    change = commit.Change(
        system.name,
        migrate=str(owners_folder),
        rename=name,
        folder=folder,
        create_key=user_id or f"{system.name} repository (pkgkiln) on {socket.gethostname()}",
        signers_add=signers,
    )
    try:
        commit.commit(change, system)
    except (BuildError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def owners_signing_key(system: SystemRepo, owner: str) -> tuple[str, str] | None:
    """The fingerprint and public key of the key that signed the repository's database, exported
    from its owner's keyring through sudo; None for an unsigned database or a key it hasn't."""
    signature = system.root / f"{system.name}.db.sig"
    if not signature.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix="pkgkiln-keys-") as folder:
        home = Path(folder) / "gnupg"
        try:
            key_id = repokeys.signature_key_id(home, signature)
            if not key_id:
                return None
            exported = subprocess.run(
                [*system_side.sudo(), "-u", owner, "gpg", "--batch", "--armor", "--export", key_id],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            found = repokeys.import_key(home, exported) if exported.strip() else []
        finally:
            subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=False)
    return (found[0], exported) if found else None


def print_key(role: str, fingerprint: str, key: repokeys.PublicKey | None, verbose: bool) -> None:
    """A key of the repository: its fingerprint and whose it is, with verbose all it says on lines of
    its own. That it has expired, or does soon, always: pacman then refuses what it signs."""
    if key is None:
        print(f"{role} {fingerprint}")
        return
    soon = style.paint(f" ({key.expiry})", style.WARNING) if key.expires_within(60) else ""
    if not verbose:
        print(f"{role} {fingerprint} {style.paint(', '.join(key.names[:1]), style.BOLD)}{soon}")
        return
    print(f"{role} {style.paint((key.names or ['(no name)'])[0], style.BOLD)}{soon}")
    details = [("also", name) for name in key.names[1:]]
    details += [
        ("fingerprint", fingerprint),
        ("algorithm", key.algorithm),
        ("created", repokeys.day(key.created)),
        ("expires", repokeys.day(key.expires) if key.expires else "never"),
    ]
    for what, value in details:
        print(f"  {style.paint(what.ljust(11), style.DIM)}  {value}")


def run_signers(action: str, fingerprints: Sequence[str], verbose: bool = False) -> int:
    """List, add or remove the people whose packages the repository takes: their keys, from the
    keyring of the person running it, certified by the repository's key."""
    system = SystemRepo.find()
    state = RepoState.load(system.name)
    if action == "list":
        # Readable by everyone, unlike the keyring of a repository that belongs to root
        keys = repokeys.read_keys(state.public_keys.read_text()) if state.public_keys.is_file() else {}
        if state.key:
            print_key("key", state.key, keys.get(state.key), verbose)
        else:
            print("key (none: repo init)")
        for fingerprint in state.signers:
            print_key("signer", fingerprint, keys.get(fingerprint), verbose)
        return 0
    if action == "export":
        if not state.key or not state.public_keys.is_file():
            print(f"{system.name} has no key of its own yet: repo init", file=sys.stderr)
            return 1
        exported = state.public_keys.read_text()
        if fingerprints:
            Path(fingerprints[0]).write_text(exported)
            print(
                f"Wrote the keys of {system.name} to {fingerprints[0]}: its own, {state.key}, and "
                f"{len(state.signers)} signers'",
                file=sys.stderr,
            )
        else:
            sys.stdout.write(exported)
        return 0
    if action == "add":
        chosen = (
            [signing.fingerprint(given) for given in fingerprints]
            if fingerprints
            else [signing.fingerprint()]
        )
        if not all(chosen):
            print(
                "Not a key of your keyring with a secret key: gpg --list-secret-keys lists them",
                file=sys.stderr,
            )
            return 1
        change = commit.Change(
            system.name, signers_add={fingerprint: signing.public_key(fingerprint) for fingerprint in chosen}
        )
    else:
        wanted = [given.replace(" ", "").upper() for given in fingerprints]
        unknown = [fingerprint for fingerprint in wanted if fingerprint not in state.signers]
        if not wanted or unknown:
            print(f"Not a signer of {system.name}: {' '.join(unknown) or '(none given)'}", file=sys.stderr)
            return 1
        signed_by = signers_of_packages(system, state, set(wanted))
        change = commit.Change(system.name, signers_remove=wanted)
        if signed_by:
            print(
                f"Signed by them, valid until rebuilt (build --add): {' '.join(sorted(signed_by))}",
                file=sys.stderr,
            )
    try:
        commit.commit(change, system)
    except (BuildError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(
        f"Signers of {system.name}: {' '.join(RepoState.load(system.name).signers) or 'none'}",
        file=sys.stderr,
    )
    return 0


def run_resign(dry_run: bool) -> int:
    """Sign the repository's packages that others signed with the key of the person running it, as they
    are: checked against the checksums of its database, and that against the repository's key."""
    system = SystemRepo.find()
    state = RepoState.load(system.name)
    own = signing.fingerprint()
    if not state.key or own not in state.signers:
        print(
            f"Your key {own or '(none)'} isn't a signer of {system.name}: repo signers add, after repo init",
            file=sys.stderr,
        )
        return 1
    with tempfile.TemporaryDirectory(prefix="pkgkiln-resign-") as folder:
        home = Path(folder) / "gnupg"
        repokeys.import_key(home, state.public_keys.read_text())
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], check=False)
        if repokeys.signer_of(home, system.db) != state.key:
            print(f"The database of {system.name} isn't signed by the repository's key", file=sys.stderr)
            return 1
        packages = repodb.Database.load(system.db).packages
        missing, wrong, links = [], [], []
        for name, package in sorted(packages.items()):
            path = system.root / package.field("FILENAME")
            if not path.is_file():
                missing.append(name)
            elif Path(f"{path}.sig").is_file() and repokeys.signer_of(home, path) == own:
                continue
            elif repodb.checksum(path) != package.field("SHA256SUM"):
                wrong.append(name)
            else:
                # Links, as gpg writes the signature next to what it signs
                links.append(Path(folder) / path.name)
                links[-1].symlink_to(path)
        if missing:
            print(f"Without a file, sync builds them again: {' '.join(missing)}", file=sys.stderr)
        if wrong:
            print(f"Not the files the database lists, nothing signed: {' '.join(wrong)}", file=sys.stderr)
            return 1
        print(f"{len(links)} of {len(packages)} packages to sign with {own}", file=sys.stderr)
        if dry_run or not links:
            return 0
        try:
            commit.sign_packages(links)
            signatures = {
                link.name: base64.b64encode(Path(f"{link}.sig").read_bytes()).decode() for link in links
            }
            commit.commit(commit.Change(system.name, signatures=signatures), system)
        except (BuildError, subprocess.CalledProcessError) as error:
            print(error, file=sys.stderr)
            return 1
        # The installed pkgkiln applies it as root, and one older than repo resign ignores signatures
        kept = [name for name in signatures if not same_signature(system.root / name, signatures[name])]
        if kept:
            print(
                f"{len(kept)} of {len(signatures)} signatures weren't replaced: the installed pkgkiln is "
                "too old for repo resign, upgrade it first (sync, then pacman -Syu). Keep the other "
                "signers until then",
                file=sys.stderr,
            )
            return 1
    others = [fingerprint for fingerprint in state.signers if fingerprint != own]
    if others and not missing:
        print(f"No package needs the other signers any more: repo signers remove {' '.join(others)}")
    return 0


def same_signature(package: Path, encoded: str) -> bool:
    """Whether a package's signature in the repository is the one given, in base64."""
    signature = Path(f"{package}.sig")
    return signature.is_file() and base64.b64encode(signature.read_bytes()).decode() == encoded


def signers_of_packages(system: SystemRepo, state: RepoState, fingerprints: set[str]) -> list[str]:
    """The packages of the repository signed by one of the keys."""
    found = []
    for name, entry in read_database(system.db).items():
        path = system.root / entry.filename
        signed = path.is_file() and Path(f"{path}.sig").is_file()
        if signed and repokeys.signer_of(state.keyring, path) in fingerprints:
            found.append(name)
    return found


def run_publish(url: str, grace: float | None, web: str | None, install: bool) -> int:
    """Serve the repository to other machines: record its URL and grace period, write the public keys
    its clients need and the pacman.conf section next to its database, and with web the snippet of a
    web server."""
    system = SystemRepo.find()
    if not url.startswith(("https://", "http://")):
        print(f"Not an HTTP(S) URL: {url}", file=sys.stderr)
        return 2
    url = url.rstrip("/")
    state = RepoState.load(system.name)
    first_time = state.publish.get("url") != url
    settings = {"url": url, "grace": grace if grace is not None else state.publish.get("grace", 24)}
    # A repository without a key of its own is signed with the person's, as before repo init
    public, own = "", ""
    if not state.key and system.signed():
        own = signing.fingerprint()
        public = signing.public_key(own) if own else ""
        if not public.strip():
            print("gpg exported no public key for the signing key", file=sys.stderr)
            return 1
    try:
        commit.commit(commit.Change(system.name, publish=settings, public_key=public), system)
    except (BuildError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    if not state.key and not system.signed():
        print(
            f"{system.name} isn't signed: its clients can't verify it, repo init gives it a key",
            file=sys.stderr,
        )
    signed = bool(state.key) or system.signed()
    print(
        f"{system.name} is served at {url}, files of removed packages go {settings['grace']}h "
        f"after (repo clean); next to its database: {system.name}.conf"
        + (f" and {system.name}.asc" if signed else ""),
        file=sys.stderr,
    )
    if first_time and system.name == DEFAULT_NAME:
        print(
            f"{DEFAULT_NAME} is the name every repository gets by default, and pacman can't use two of the "
            "same name: if its clients may use someone else's as well, give it one of its own first "
            "(repo migrate --name NAME)",
            file=sys.stderr,
        )
    if trusted := [state.key, *state.signers] if state.key else [own] if own else []:
        print(f"\n{client_steps(system.name, url, trusted)}", file=sys.stderr)
    if web:
        snippet = web_snippet(web, system.name, url, system.root)
        if install:
            target = SNIPPET_FOLDERS[web] / f"pkgkiln-{system.name}{'.conf' if web == 'nginx' else '.caddy'}"
            as_root(["install", "-d", "-m", "755", str(target.parent)])
            install_as_root(snippet, target)
            print(f"Wrote {target}: include it in the server's configuration, and reload it", file=sys.stderr)
        else:
            sys.stdout.write(snippet)
    return 0


def run_use(name: str, url: str, fingerprint: str, dry_run: bool, replace: bool = False) -> int:
    """Use a served repository on this host: its key, checked against the fingerprint given out of
    band, added to pacman's keyring and locally signed, and its section in /etc/pacman.d, which
    pacman.conf includes before the other repositories. One of the same name at another address may be
    another person's, as pkgkiln is everyone's default: only replace puts this one in its place."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name) or not url.startswith(("https://", "http://")):
        print("pkgkiln repo use: expected --name NAME and an HTTP(S) --url", file=sys.stderr)
        return 2
    url = url.rstrip("/")
    wanted = fingerprint.replace(" ", "").upper()
    if not re.fullmatch(r"[0-9A-F]{40}", wanted):
        print(f"Not a full fingerprint: {fingerprint}", file=sys.stderr)
        return 2
    if (used := pacmanconf.included_server(name)) not in ("", url) and not replace:
        print(
            f"There is a repository {name} already, from {used}. If it moved to {url}, or this one is to "
            "take its place: --replace. pacman can't use two of the same name, so to have both, the owner "
            "of one has to give it another (repo migrate --name).",
            file=sys.stderr,
        )
        return 1
    try:
        with urllib.request.urlopen(f"{url}/{name}.asc", timeout=60) as response:
            armoured = response.read().decode()
    except (OSError, ValueError) as error:
        print(f"Couldn't fetch {url}/{name}.asc: {error}", file=sys.stderr)
        return 1
    # The repository's key, and the signers' keys it certified; others aren't trusted
    with tempfile.TemporaryDirectory(prefix="pkgkiln-keys-") as home:
        found = repokeys.import_key(Path(home), armoured)
        if wanted not in found:
            print(
                f"{url}/{name}.asc is the key {', '.join(found) or 'of nobody'}, not {wanted}",
                file=sys.stderr,
            )
            return 1
        signers = [
            other for other in found if other != wanted and repokeys.certified_by(Path(home), wanted, other)
        ]
        for other in sorted(set(found) - {wanted, *signers}):
            print(f"Leaving out {other}: {wanted} didn't certify it", file=sys.stderr)
        trusted = [wanted, *signers]
        # Only those go into pacman's keyring
        armoured = repokeys.export(Path(home), trusted)
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "gpg-agent"], check=False)
    include = pacmanconf.include_file(name)
    section, conf = pacmanconf.section(name, url), pacmanconf.PACMAN_CONF.resolve()
    text = conf.read_text()
    try:
        added = pacmanconf.with_include(text, name)
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    first = pacmanconf.first_repository(text)
    place = f"{conf}, above [{first}]" if first else str(conf)
    line = f"Include = {include}"
    if dry_run:
        print(f"Would add and locally sign {' '.join(trusted)}, and write {include}:\n{section}")
        if added != text:
            print(f"Would add to {place}:\n{line}")
        return 0
    with tempfile.NamedTemporaryFile("w", suffix=".asc", prefix="pkgkiln-") as key_file:
        key_file.write(armoured)
        key_file.flush()
        as_root(["pacman-key", "--add", key_file.name])
    for key in trusted:
        as_root(["pacman-key", "--lsign-key", key])
    install_as_root(section, include)
    if added != text:
        install_as_root(added, conf)
        print(f"Added to {place}: {line}", file=sys.stderr)
    if problem := overrides.order_problem(name, overrides.repositories()):
        print(f"{name} is set up, but {problem}", file=sys.stderr)
    else:
        print(f"{name} is set up, pacman -Syu syncs it", file=sys.stderr)
    return 0
