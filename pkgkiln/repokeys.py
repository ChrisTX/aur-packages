"""The repository's keyring (docs/design/library.md, Signing): its own key, which signs the database,
and the public keys of its signers, certified by it, which the packages' signatures are checked
against. A gpg home of its own next to the repository's state (mode 700, root's for a repository that
belongs to root); every call names it, so nothing falls back to a person's keyring.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


def gpg(home: Path, *arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """gpg on the repository's keyring, in batch mode, with its machine-readable status on stdout."""
    return subprocess.run(
        ["gpg", "--homedir", str(home), "--batch", "--no-tty", "--status-fd", "1", *arguments],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def ensure(home: Path) -> None:
    """The keyring's folder, only its owner's, as gpg wants it."""
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)


def generate(home: Path, user_id: str) -> str:
    """Generate the repository's key, without a passphrase (the folder's permissions protect it), for
    signing only; its fingerprint."""
    ensure(home)
    result = gpg(home, "--passphrase", "", "--quick-gen-key", user_id, "ed25519", "sign", "never")
    if result.returncode:
        raise RuntimeError(f"gpg couldn't generate the repository's key: {result.stderr.strip()}")
    for line in result.stdout.splitlines():
        # [GNUPG:] KEY_CREATED P <fingerprint>
        if line.startswith("[GNUPG:] KEY_CREATED "):
            return line.split()[-1]
    raise RuntimeError("gpg generated a key without saying which")


def import_key(home: Path, armoured: str) -> list[str]:
    """Import public keys; the fingerprints of their primary keys."""
    ensure(home)
    result = gpg(home, "--import", stdin=armoured)
    found = [
        line.split()[-1] for line in result.stdout.splitlines() if line.startswith("[GNUPG:] IMPORT_OK ")
    ]
    if result.returncode and not found:
        raise RuntimeError(f"gpg couldn't import the key: {result.stderr.strip()}")
    return list(dict.fromkeys(found))


def export(home: Path, fingerprints: list[str]) -> str:
    """The public keys, armoured, with their certifications."""
    if not fingerprints:
        return ""
    result = gpg(home, "--armor", "--export", *fingerprints)
    if result.returncode:
        raise RuntimeError(f"gpg couldn't export {' '.join(fingerprints)}: {result.stderr.strip()}")
    # The status lines share stdout with the armoured keys
    armoured = [line for line in result.stdout.splitlines() if not line.startswith("[GNUPG:]")]
    return "\n".join(armoured) + "\n" if armoured else ""


def certify(home: Path, by: str, fingerprint: str) -> None:
    """Certify a signer's key with the repository's key, exportable, for clients to check it by the
    repository's fingerprint alone."""
    result = gpg(home, "--yes", "--local-user", by, "--quick-sign-key", fingerprint)
    if result.returncode:
        raise RuntimeError(f"gpg couldn't certify {fingerprint}: {result.stderr.strip()}")


def remove(home: Path, fingerprint: str) -> None:
    """Take a signer's public key out of the keyring."""
    gpg(home, "--yes", "--delete-keys", fingerprint)


def sign(home: Path, key: str, path: Path) -> None:
    """Write <path>.sig, a detached binary signature of path, with the repository's key."""
    result = gpg(
        home,
        "--yes",
        "--no-armor",
        "--local-user",
        key,
        "--output",
        f"{path}.sig",
        "--detach-sign",
        str(path),
    )
    if result.returncode:
        raise RuntimeError(f"gpg couldn't sign {path.name}: {result.stderr.strip()}")


def signer_of(home: Path, path: Path) -> str | None:
    """The primary key's fingerprint of a valid signature of path (<path>.sig) by a key of the keyring,
    None for none."""
    result = gpg(home, "--verify", f"{path}.sig", str(path))
    for line in result.stdout.splitlines():
        # [GNUPG:] VALIDSIG <key> <date> <time> <expires> <version> <reserved> <pk algo> <hash algo>
        # <class> <primary key>
        if line.startswith("[GNUPG:] VALIDSIG "):
            return line.split()[-1]
    return None


def signature_key_id(home: Path, signature: Path) -> str:
    """The long key ID a detached signature says it was made with, read with an empty keyring."""
    ensure(home)
    result = gpg(home, "--list-packets", str(signature))
    match = re.search(r"keyid ([0-9A-F]{16})", result.stdout + result.stderr)
    return match[1] if match else ""


def certified_by(home: Path, by: str, fingerprint: str) -> bool:
    """Whether a key of the keyring carries a valid certification by another."""
    result = gpg(home, "--with-colons", "--check-signatures", fingerprint)
    # sig:!:… :<issuer key id>:… — the issuer's long key id is the fingerprint's last 16 digits
    return any(
        line.startswith("sig:!:") and line.split(":")[4].upper() == by.upper()[-16:]
        for line in result.stdout.splitlines()
    )
