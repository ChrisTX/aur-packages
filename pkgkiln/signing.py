"""Signing package files and databases, apart from makepkg (docs/design/library.md, keys and signing).

A detached, binary signature next to the file (<file>.sig), as pacman expects, from the keyring of
the user that runs it, with the key makepkg signs with: $GPGKEY, else the GPGKEY of makepkg.conf (the
user's ~/.config/pacman/makepkg.conf over /etc/makepkg.conf, as makepkg reads them), else gpg's
default key. Never makepkg's keyring for the sources (aur sync -K's GNUPGHOME).
"""

import functools
import os
import re
import subprocess
from pathlib import Path


def key() -> str:
    """The key to sign with: $GPGKEY, else makepkg.conf's, empty for gpg's default key."""
    return os.environ.get("GPGKEY") or makepkg_key()


@functools.cache
def makepkg_key() -> str:
    """The GPGKEY of makepkg's configuration, read by makepkg's own loader, which honours
    $MAKEPKG_CONF; empty without one, or without makepkg."""
    script = 'source /usr/share/makepkg/util.sh && load_makepkg_config && printf %s "${GPGKEY-}"'
    environment = {name: value for name, value in os.environ.items() if name != "GPGKEY"}
    try:
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=False, env=environment
        )
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def sign(path: Path) -> None:
    """Write <path>.sig, a detached binary signature of path."""
    chosen = key()
    subprocess.run(
        [
            "gpg",
            "--detach-sign",
            "--no-armor",
            "--batch",
            "--yes",
            *(["--local-user", chosen] if chosen else []),
            "--output",
            f"{path}.sig",
            "--",
            str(path),
        ],
        check=True,
    )


def fingerprint(chosen: str = "") -> str:
    """The primary key's fingerprint of a secret key of the person's keyring: the one given, else
    $GPGKEY, else gpg's default (its first secret key); empty for none."""
    wanted = chosen or key()
    listed = subprocess.run(
        ["gpg", "--batch", "--with-colons", "--list-secret-keys", *([wanted] if wanted else [])],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    # A sec line, then its fingerprint's line: nine empty fields, then the fingerprint
    lines = listed.splitlines()
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if line.startswith("sec:") and (match := re.match(r"^\w+:{9}([0-9A-F]{40}):", following)):
            return match[1]
    return ""


def public_key(fingerprint: str) -> str:
    """The armoured public key of a key of the person's keyring."""
    return subprocess.run(
        ["gpg", "--batch", "--armor", "--export", fingerprint], capture_output=True, text=True, check=True
    ).stdout
