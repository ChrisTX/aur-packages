"""The watches of watches.toml: which become notes, from archlinux.org's answers."""

from pathlib import Path
from typing import Any

import pytest

from aur_packages import updates, watches

ROOT = Path(__file__).resolve().parent.parent

WATCHES = """
[dotnet-11]
archpkg = "dotnet-sdk-11.0"
folder = "powershell"
note = "powershell can move"

[other]
archpkg = "other"
folder = "other"
note = "other can move"
"""


def answers(results: dict[str, list[dict[str, str]] | None]) -> Any:
    """archlinux.org's answers by package name: its results, or None for no answer."""

    def request_json(url: str) -> Any:
        name = url.rsplit("=", 1)[1]
        found = results[name]
        return None if found is None else {"results": found}

    return request_json


def test_repository_watches_load() -> None:
    """watches.toml of this repository has every field, and names packages of the repository."""
    for watch in watches.load(ROOT).values():
        assert (ROOT / watch["folder"] / "PKGBUILD").is_file() or (ROOT / "local" / watch["folder"]).is_dir()


def test_load_refuses_a_watch_without_a_field(tmp_path: Path) -> None:
    (tmp_path / "watches.toml").write_text('[x]\narchpkg = "a"\nfolder = "b"\n')
    with pytest.raises(ValueError, match=r"\[x\] lacks note"):
        watches.load(tmp_path)


def test_notes_only_for_packages_that_exist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "watches.toml").write_text(WATCHES)
    monkeypatch.setattr(
        watches,
        "request_json",
        answers(
            {
                "dotnet-sdk-11.0": [
                    {
                        "pkgname": "dotnet-sdk-11.0",
                        "repo": "extra-testing",
                        "pkgver": "11.0.1.sdk101",
                        "pkgrel": "1",
                    },
                    # A search result of another name isn't the package
                    {"pkgname": "dotnet-sdk-11.0-bin", "repo": "extra", "pkgver": "1", "pkgrel": "1"},
                ],
                "other": [],
            }
        ),
    )
    assert watches.notes(tmp_path) == [
        {
            "folder": "powershell",
            "reference": "archpkg dotnet-sdk-11.0",
            "url": "https://archlinux.org/packages/?name=dotnet-sdk-11.0",
            "message": "powershell can move (11.0.1.sdk101-1 in extra-testing)",
        }
    ]


def test_without_an_answer_the_last_notes_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "watches.toml").write_text(WATCHES)
    monkeypatch.setattr(watches, "request_json", answers({"dotnet-sdk-11.0": [], "other": None}))
    assert watches.notes(tmp_path) is None
    previous = {"watches": [{"folder": "powershell", "reference": "archpkg x", "message": "m"}]}
    checkout = type("Checkout", (), {"root": tmp_path})()
    assert updates.watch_notes(checkout, previous) == previous["watches"]
