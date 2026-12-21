"""Signing package files and databases, apart from makepkg (docs/design/library.md, keys and signing).

A detached, binary signature next to the file (<file>.sig), as pacman expects, with the key of
$GPGKEY, else gpg's default key, from the keyring of the user that runs it, as aur build --sign and
repo-add --sign do; never makepkg's GPGKEY or its keyring for the sources.
"""

import os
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
