"""Signing apart from makepkg."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from aur_packages import signing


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
