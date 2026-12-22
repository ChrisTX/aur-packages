"""The AUR's packages of the aurutils repository that need a look."""

from pathlib import Path
from typing import Any

import pytest

from pkgkiln import (
    aurstatus,
    build,
    maintainers,
    rebuild,
    reinstall,
    resolve,
    status,
    syncdb,
    tray_icon,
    unneeded,
)
from pkgkiln.repo import Checkout


class FakeSystem:
    """SystemRepo with find() giving a repository in a folder."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def find(self) -> build.SystemRepo:
        return build.SystemRepo("aur", self.root, self.root / "aur.db.tar.zst")


def desc(name: str, version: str = "1-1", base: str | None = None, text: str = "") -> str:
    lines = [f"%NAME%\n{name}", f"%BASE%\n{base or name}", f"%VERSION%\n{version}"]
    return "\n\n".join([*lines, *([f"%DESC%\n{text}"] if text else [])]) + "\n"


def aur(
    version: str = "1-1", maintainer: str | None = "someone", out_of_date: int | None = None
) -> dict[str, Any]:
    return {"Version": version, "Maintainer": maintainer, "OutOfDate": out_of_date}


def test_findings() -> None:
    entries = {
        entry.name: entry
        for entry in map(
            unneeded.parse_desc,
            [
                desc("fine"),
                desc("orphan"),
                desc("flagged"),
                desc("flagged-debug", base="flagged", text="Detached debugging symbols for flagged"),
                desc("gone"),
                desc("ahead", version="0.2.48-1"),
                desc("tool-git", version="1.2.r50-1"),
                desc("ours", version="9-1"),
                desc("split-a", base="split"),
                desc("split-b", base="split"),
            ],
        )
    }
    info = {
        "fine": aur(),
        "orphan": aur(maintainer=None),
        "flagged": aur(out_of_date=1784443203),
        "ahead": aur("0.2.45-1"),
        "tool-git": aur("1.2.r10-1"),
        "split": aur(maintainer=None, out_of_date=1784443203),
    }
    assert aurstatus.findings(entries, {"ours"}, info) == {
        "ahead": ["newer here than the AUR's 0.2.45-1, built from a changed PKGBUILD"],
        "flagged": ["flagged out of date since 2026-07-19"],
        "gone": ["not on the AUR any more"],
        "orphan": ["orphaned"],
        "split": ["orphaned", "flagged out of date since 2026-07-19"],
    }


def test_other_maintainers_since_the_review() -> None:
    entries = {e.name: e for e in map(unneeded.parse_desc, map(desc, ("taken", "same", "orphan", "new")))}
    info = {name: aur() for name in ("taken", "same", "new")} | {"orphan": aur(maintainer=None)}
    # No new commit is needed: the new maintainer can push one any time
    reviewed = {
        "taken": {"commit": "a", "maintainers": ["former"]},
        "same": {"commit": "a", "maintainers": ["someone"]},
        "orphan": {"commit": "a", "maintainers": ["former"]},
    }
    assert aurstatus.findings(entries, set(), info, reviewed) == {
        "taken": ["maintainers changed: former -> someone since its review"],
        "orphan": ["orphaned"],
    }


def test_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    # One note per finding, its reference with the finding, so that a dismissed one comes back when
    # it changes (flagged again, a newer version)
    entries = {e.name: e for e in map(unneeded.parse_desc, [desc("orphan"), desc("fine")])}
    system = type("System", (), {"db": Path("/nonexistent"), "name": "pkgkiln-test"})()
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
    monkeypatch.setattr(aurstatus, "read_database", lambda db: entries)
    monkeypatch.setattr(aurstatus, "our_names", lambda checkout: set())
    info = {"orphan": aur(maintainer=None, out_of_date=1784443203), "fine": aur()}
    monkeypatch.setattr(maintainers, "aur_info", lambda names: info)
    found = aurstatus.notes(None)  # type: ignore[arg-type]
    assert found == [
        {
            "folder": "orphan",
            "reference": "aur orphaned",
            "message": "orphaned",
            "url": "https://aur.archlinux.org/pkgbase/orphan",
        },
        {
            "folder": "orphan",
            "reference": "aur flagged out of date since 2026-07-19",
            "message": "flagged out of date since 2026-07-19",
            "url": "https://aur.archlinux.org/pkgbase/orphan",
        },
    ]
    # The tray shows them as package and finding
    assert tray_icon.note_line(found[0]) == "orphan: orphaned"


def test_aur_notes_of_the_daily_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """status keeps the notes of its last run where the AUR can't be asked."""
    previous = {"aur": [{"folder": "x", "reference": "aur orphaned", "message": "orphaned"}]}
    monkeypatch.setattr(status, "SystemRepo", FakeSystem(tmp_path))
    monkeypatch.setattr(status, "read_database", lambda db: {})
    monkeypatch.setattr(reinstall, "installed_entries", dict)
    monkeypatch.setattr(syncdb, "refresh", lambda: tmp_path)
    monkeypatch.setattr(syncdb, "updates", lambda dbpath: [])
    monkeypatch.setattr(resolve, "system_satisfier", lambda dbpath: lambda dependency: None)
    monkeypatch.setattr(rebuild, "due", lambda *args, **kwargs: {})

    def unreachable(checkout: Any) -> list[dict[str, str]]:
        raise OSError("no network")

    monkeypatch.setattr(aurstatus, "notes", unreachable)
    checkout = Checkout(tmp_path, tmp_path)
    assert status.gather(checkout, previous)["aur"] == previous["aur"]
    assert status.gather(checkout)["aur"] == []
