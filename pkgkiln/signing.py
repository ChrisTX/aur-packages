"""Signing package files and databases, apart from makepkg (docs/design/library.md, keys and signing).

A detached, binary signature next to the file (<file>.sig), as pacman expects, with the key of
$GPGKEY, else gpg's default key, from the keyring of the user that runs it, as aur build --sign and
repo-add --sign do; never makepkg's GPGKEY or its keyring for the sources.
"""

import os
import re
import subprocess
from pathlib import Path


def key() -> str:
    """The key to sign with: $GPGKEY, empty for gpg's default key."""
    return os.environ.get("GPGKEY", "")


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
