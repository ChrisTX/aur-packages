"""The repo commands: the explicit packages of the system's aurutils repository, and taking out what
nothing explicit needs (docs/design/library.md, step 3).

Like pacman's install reasons: a package is explicit when asked for, else only needed by others;
autoremove takes out what no explicit package needs, to run or to build, with its files, through the
database writer of repodb under repo-add's lock, signed like the database.
"""

import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from aur_packages import keys, signing
from aur_packages.build import BuildError, SystemRepo, as_root, install_as_root
from aur_packages.repostate import RepoState
from aur_packages.unneeded import installed_packages, read_database


def known(names: Sequence[str], packages: set[str], repository: str) -> bool:
    """Whether every name is a package of the repository; says which aren't."""
    unknown = sorted(set(names) - packages)
    if unknown:
        print(f"Not in {repository}: {' '.join(unknown)}", file=sys.stderr)
    return not unknown


def run_list(explicit_only: bool, unneeded_only: bool) -> int:
    """The packages of the repository, each with its reason: explicit, or needed by others, or
    unneeded (what autoremove takes out)."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    state = RepoState.load(system.name)
    unneeded = set(state.unneeded(entries)) if state.exists else set()
    for name in sorted(entries):
        reason = "explicit" if name in state.explicit else "unneeded" if name in unneeded else "dependency"
        if (explicit_only and reason != "explicit") or (unneeded_only and reason != "unneeded"):
            continue
        print(f"{name} {entries[name].version} ({reason})")
    if not state.exists:
        print(
            f"{system.name} has no explicit packages yet: repo explicit --from-installed marks the "
            "installed ones, repo explicit NAME… others",
            file=sys.stderr,
        )
    return 0


def run_mark(names: Sequence[str], explicit: bool, from_installed: bool = False) -> int:
    """Mark packages as explicit (with from_installed, those installed on this host) or as needed by
    others only."""
    system = SystemRepo.find()
    entries = read_database(system.db)
    if not names and not from_installed:
        print("aur-packages repo: expected packages", file=sys.stderr)
        return 2
    if not known(names, set(entries), system.name):
        return 1
    state = RepoState.load(system.name)
    chosen = set(names)
    if from_installed:
        chosen |= installed_packages() & set(entries)
    if explicit:
        state.mark_explicit(chosen)
    else:
        state.mark_dependency(chosen)
    state.save()
    reason = "explicit" if explicit else "only needed by others"
    print(
        f"Marked {len(chosen)} packages of {system.name} {reason} ({len(state.explicit)} explicit)",
        file=sys.stderr,
    )
    return 0


def run_autoremove(dry_run: bool) -> int:
    """Take out the packages of the repository that no explicit package needs, with their files."""
    system = SystemRepo.find()
    state = RepoState.load(system.name)
    if not state.exists:
        # Without an explicit list nothing is needed, and everything would go
        print(
            f"{system.name} has no explicit packages yet, autoremove would take out everything: "
            "repo explicit --from-installed marks the installed ones first",
            file=sys.stderr,
        )
        return 1
    entries = read_database(system.db)
    names = state.unneeded(entries)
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
    state.forget_missing(read_database(system.db))
    state.save()
    print(
        f"Removed {len(names)} packages from {system.name}, pacman -Syu syncs its database",
        file=sys.stderr,
    )
    return 0


def run_clean() -> int:
    """Delete the package files the database doesn't list, older than it (SystemRepo.remove_unlisted)."""
    system = SystemRepo.find()
    removed = system.remove_unlisted()
    if not removed:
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
    return f"[{name}]\nSigLevel = Required\nServer = {url}\n"


def web_snippet(server: str, name: str, url: str, root: Path) -> str:
    """The configuration snippet of a web server for the repository's folder at its URL."""
    parsed = urllib.parse.urlsplit(url)
    return WEB_TEMPLATES[server].format(
        name=name, host=parsed.hostname or "the host", path=parsed.path.rstrip("/"), root=root
    )


def run_publish(url: str, grace: float | None, web: str | None, install: bool) -> int:
    """Serve the repository to other machines: record its URL and grace period, write its public key
    and the pacman.conf section next to its database, and with web the snippet of a web server."""
    system = SystemRepo.find()
    if not url.startswith(("https://", "http://")):
        print(f"Not an HTTP(S) URL: {url}", file=sys.stderr)
        return 2
    url = url.rstrip("/")
    state = RepoState.load(system.name)
    state.publish = {"url": url, "grace": grace if grace is not None else state.publish.get("grace", 24)}
    state.save()
    (system.root / f"{system.name}.conf").write_text(pacman_section(system.name, url))
    if system.signed():
        key = signing.key()
        exported = subprocess.run(
            ["gpg", "--export", "--armor", *([key] if key else [])],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if not exported.strip():
            print("gpg exported no public key for the signing key", file=sys.stderr)
            return 1
        (system.root / f"{system.name}.asc").write_text(exported)
    else:
        print(
            f"{system.name} isn't signed: its clients can't verify it, sign it with build --add --sign",
            file=sys.stderr,
        )
    print(
        f"{system.name} is served at {url}, files of removed packages go {state.publish['grace']}h "
        f"after (repo clean); next to its database: {system.name}.conf"
        + (f" and {system.name}.asc" if system.signed() else ""),
        file=sys.stderr,
    )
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


def run_use(name: str, url: str, fingerprint: str, dry_run: bool) -> int:
    """Use a served repository on this host: its key, checked against the fingerprint given out of
    band, added to pacman's keyring and locally signed, and its section in /etc/pacman.d."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name) or not url.startswith(("https://", "http://")):
        print("aur-packages repo use: expected --name NAME and an HTTP(S) --url", file=sys.stderr)
        return 2
    url = url.rstrip("/")
    wanted = fingerprint.replace(" ", "").upper()
    if not re.fullmatch(r"[0-9A-F]{40}", wanted):
        print(f"Not a full fingerprint: {fingerprint}", file=sys.stderr)
        return 2
    try:
        with urllib.request.urlopen(f"{url}/{name}.asc", timeout=60) as response:
            armoured = response.read().decode()
    except (OSError, ValueError) as error:
        print(f"Couldn't fetch {url}/{name}.asc: {error}", file=sys.stderr)
        return 1
    with tempfile.NamedTemporaryFile("w", suffix=".asc", prefix="pkgkiln-") as key_file:
        key_file.write(armoured)
        key_file.flush()
        found = keys.file_fingerprints(Path(key_file.name))
    if wanted not in found:
        print(f"{url}/{name}.asc is the key {', '.join(found) or 'of nobody'}, not {wanted}", file=sys.stderr)
        return 1
    include = Path(f"/etc/pacman.d/pkgkiln-{name}.conf")
    if dry_run:
        print(f"Would add and locally sign {wanted}, and write {include}:\n{pacman_section(name, url)}")
        return 0
    with tempfile.NamedTemporaryFile("w", suffix=".asc", prefix="pkgkiln-") as key_file:
        key_file.write(armoured)
        key_file.flush()
        as_root(["pacman-key", "--add", key_file.name])
    as_root(["pacman-key", "--lsign-key", wanted])
    install_as_root(pacman_section(name, url), include)
    if f"Include = {include}" not in Path("/etc/pacman.conf").read_text():
        print(
            f"Add this line to /etc/pacman.conf, after [options], then pacman -Syu:\nInclude = {include}",
            file=sys.stderr,
        )
    else:
        print(f"{name} is set up, pacman -Syu syncs it", file=sys.stderr)
    return 0
