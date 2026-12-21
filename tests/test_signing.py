"""Signing apart from makepkg."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import signing

# The real lookup, which the tests' fixture stubs
REAL_MAKEPKG_KEY = signing.makepkg_key


def test_sign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    file = tmp_path / "r.db.tar.zst"
    monkeypatch.delenv("GPGKEY", raising=False)
    signing.sign(file)
    # gpg's default key without GPGKEY, a binary detached signature next to the file
    assert calls[-1] == [
        "gpg",
        "--detach-sign",
        "--no-armor",
        "--batch",
        "--yes",
        "--output",
        f"{file}.sig",
        "--",
        str(file),
    ]
    monkeypatch.setenv("GPGKEY", "0123ABCD")
    signing.sign(file)
    assert calls[-1][5:7] == ["--local-user", "0123ABCD"]


def test_the_key_of_makepkg_conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key makepkg signs with: $GPGKEY, else makepkg.conf's, else gpg's default (empty)."""
    monkeypatch.delenv("GPGKEY", raising=False)
    assert signing.key() == ""
    monkeypatch.setattr(signing, "makepkg_key", REAL_MAKEPKG_KEY)
    conf = tmp_path / "makepkg.conf"
    conf.write_text('GPGKEY="A094C396336132E1D4F8AC92EE10C8754F8DD1EC"\n')
    monkeypatch.setenv("MAKEPKG_CONF", str(conf))
    REAL_MAKEPKG_KEY.cache_clear()
    assert signing.key() == "A094C396336132E1D4F8AC92EE10C8754F8DD1EC"
    monkeypatch.setenv("GPGKEY", "CF721E91470A74A6979689C71892750B4E184E2A")
    assert signing.key() == "CF721E91470A74A6979689C71892750B4E184E2A"
