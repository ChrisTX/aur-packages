"""The repository's keyring (docs/design/library.md, Signing): its own key, which signs the database,
and the public keys of its signers, certified by it, which the packages' signatures are checked
against. A gpg home of its own next to the repository's state (mode 700, root's for a repository that
belongs to root); every call names it, so nothing falls back to a person's keyring.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# OpenPGP's numbers of the algorithms, for keys without a named curve
ALGORITHMS = {"1": "RSA", "17": "DSA", "19": "ECDSA", "22": "EdDSA"}


@dataclass
class PublicKey:
    """What a public key says about itself: whose it is, and since and until when."""

    fingerprint: str = ""
    names: list[str] = field(default_factory=list)
    algorithm: str = ""
    # Seconds since the epoch, 0 for one that never expires
    created: int = 0
    expires: int = 0

    @property
    def expiry(self) -> str:
        """The day it expires or did, empty for never."""
        if not self.expires:
            return ""
        return f"{'expired' if self.expires <= time.time() else 'expires'} {day(self.expires)}"

    def expires_within(self, days: int) -> bool:
        """Whether it has expired, or does in that many days."""
        return 0 < self.expires <= time.time() + days * 86400


def day(when: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(when))


def read_keys(armoured: str) -> dict[str, PublicKey]:
    """The public keys of an armoured export by fingerprint, read without importing them anywhere."""
    with tempfile.TemporaryDirectory(prefix="pkgkiln-") as home:
        listing = gpg(Path(home), "--with-colons", "--show-keys", stdin=armoured).stdout
    keys: dict[str, PublicKey] = {}
    key, primary = PublicKey(), False
    for line in listing.splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            algorithm = fields[16] or f"{ALGORITHMS.get(fields[3], fields[3])} {fields[2]}"
            key = PublicKey(algorithm=algorithm, created=int(fields[5] or 0), expires=int(fields[6] or 0))
            primary = True
        elif fields[0] == "fpr" and primary:
            key.fingerprint, primary = fields[9], False
            keys[key.fingerprint] = key
        elif fields[0] == "uid":
            key.names.append(fields[9].replace(r"\x3a", ":"))
    return keys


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
