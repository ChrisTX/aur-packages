"""The AUR's packages of the aurutils repository that need a look."""

from typing import Any

from aur_packages import aurstatus, unneeded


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
