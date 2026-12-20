"""search: Arch's repositories, the local registries and the AUR in one list."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from aur_packages import aurweb, search
from tests.test_resolve import make_chain


@pytest.fixture
def results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[search.Result]:
    chain = make_chain(tmp_path, monkeypatch)
    records: dict[str, dict[str, Any]] = {
        "lib": {
            "Name": "lib",
            "Version": "2.0-1",
            "PackageBase": "lib",
            "Description": "lib",
            "Maintainer": None,
        },
        "lib-git": {
            "Name": "lib-git",
            "Version": "r9-1",
            "PackageBase": "lib-git",
            "Description": "lib from git",
            "Maintainer": "someone",
            "OutOfDate": 1790000000,
        },
        "libarch": {
            "Name": "libarch",
            "Version": "1-1",
            "PackageBase": "libarch",
            "Description": "lib in Arch",
            "Maintainer": "someone",
        },
    }
    searched: list[tuple[str, str]] = []

    def aur_search(term: str, by: str = "name-desc") -> list[dict[str, Any]]:
        searched.append((term, by))
        return [r for name, r in records.items() if name != "lib"]

    monkeypatch.setattr(aurweb, "search", aur_search)
    monkeypatch.setattr(aurweb, "info", lambda names: {n: records[n] for n in names if n in records})

    def arch(terms: Sequence[str]) -> list[search.Result]:
        return [search.Result("extra", "libarch", "1-2", "lib in Arch")]

    found = search.search(
        ["^lib"],
        chain,
        arch=arch,
        installed=lambda: {"lib": "2.1-1", "libarch": "1-1"},
        repository=lambda: {"lib"},
    )
    # The AUR got the term without the regular expression's ^
    assert searched == [("lib", "name-desc")]
    return found


def test_order_and_marks(results: list[search.Result]) -> None:
    assert [(r.source, r.name) for r in results] == [
        ("extra", "libarch"),
        ("ours", "lib"),
        ("aur", "lib-git"),
        ("aur", "libarch"),
    ]
    extra, ours, git, aur_arch = results
    assert extra.notes == ["installed: 1-1"]
    # Ours, with the AUR's version and status, installed and in the repository
    assert ours.notes == ["aur: 2.0-1, orphaned", "installed", "in the aurutils repository"]
    assert git.notes == ["flagged out of date"]
    assert aur_arch.notes == ["also in extra", "installed"]
    assert ours.lines() == [
        "ours/lib 2.1-1 [aur: 2.0-1, orphaned] [installed] [in the aurutils repository]",
        "    lib",
    ]


def test_matches() -> None:
    assert search.matches(["^tree", "sql"], "tree-sitter-sql", "")
    assert search.matches(["SQL"], "x", "a SQL grammar")
    assert not search.matches(["^sql"], "tree-sitter-sql", "")
