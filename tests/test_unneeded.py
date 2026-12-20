"""The packages of the aurutils repository nothing needs."""

import io
import subprocess
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from aur_packages import build, unneeded


def desc(
    name: str, version: str = "1-1", base: str | None = None, text: str = "", **sections: list[str]
) -> str:
    lines = [f"%NAME%\n{name}", f"%BASE%\n{base or name}", f"%VERSION%\n{version}"]
    if text:
        lines.append(f"%DESC%\n{text}")
    lines += [f"%{key.upper()}%\n" + "\n".join(values) for key, values in sections.items()]
    return "\n\n".join(lines) + "\n"


def database(path: Path, descs: list[str]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for text in descs:
            name = text.split("\n")[1]
            data = text.encode()
            info = tarfile.TarInfo(f"{name}-1-1/desc")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_debug() -> None:
    symbols = "Detached debugging symbols for "
    assert unneeded.parse_desc(desc("xeus6-debug", base="xeus6", text=symbols + "xeus6")).debug
    # Called like one, but its own pkgbase
    assert not unneeded.parse_desc(desc("java-debug", text="Java debugging tools")).debug
    # Of a split package's base, but not makepkg's
    assert not unneeded.parse_desc(desc("tool-debug", base="tool", text="A debugger")).debug


def test_unneeded(tmp_path: Path) -> None:
    symbols = "Detached debugging symbols for "
    entries = unneeded.read_database(
        database(
            tmp_path / "aur.db.tar.gz",
            [
                desc("lfortran", depends=["xeus-zmq", "glibc"], makedepends=["xeus>=6"]),
                desc("lfortran-debug", base="lfortran", text=symbols + "lfortran"),
                desc("xeus-zmq", depends=["xeus>=6"]),
                # Provides xeus in the version wanted, a build dependency only
                desc("xeus6", version="6.2.1-1", provides=["xeus=6.2.1"], makedepends=["cmake"]),
                desc("xeus6-debug", base="xeus6", text=symbols + "xeus6"),
                # Provides it in a version that doesn't satisfy
                desc("xeus3", version="3.2.0-2", provides=["xeus=3.2.0"]),
                # Left over from an uninstalled package, with its debug package
                desc("gone", depends=["gone-lib"]),
                desc("gone-lib"),
                desc("gone-lib-debug", base="gone-lib", text=symbols + "gone-lib"),
                desc("java-debug"),
                # Installed itself, with a split sibling that isn't
                desc("tool"),
                desc("tool-docs", base="tool"),
                # An installed debug package keeps only itself
                desc("lib", depends=["dep"]),
                desc("lib-debug", base="lib", text=symbols + "lib"),
                desc("dep"),
            ],
        )
    )
    assert unneeded.unneeded(entries, {"lfortran", "xeus-zmq", "tool", "glibc", "lib-debug"}) == [
        "dep",
        "gone",
        "gone-lib",
        "gone-lib-debug",
        "java-debug",
        "lib",
        "xeus3",
    ]
    # An installed package called like a debug package is needed like any other
    assert "java-debug" not in unneeded.unneeded(entries, {"java-debug"})


def test_filename() -> None:
    text = desc("tool") + "\n%FILENAME%\ntool-1-1-x86_64.pkg.tar.zst\n"
    assert unneeded.parse_desc(text).filename == "tool-1-1-x86_64.pkg.tar.zst"


def test_rebuild_targets() -> None:
    # The rebuild of --rebuild-all (build.rebuild_targets, on this module's entries): one target per
    # pkgbase, each after what it depends on, ours, the ignored and the rebuilt left out
    debug = "Detached debugging symbols for app"
    entries = {
        entry.name: entry
        for entry in map(
            unneeded.parse_desc,
            [
                desc("app", depends=["libfoo>=2"], makedepends=["tool"]),
                desc("app-debug", base="app", text=debug),
                desc("libfoo-bin", base="libfoo-split", provides=["libfoo=2.1"]),
                desc("libfoo-docs", base="libfoo-split"),
                desc("tool", depends=["ours"]),
                desc("ours"),
                desc("ignored", depends=["tool"]),
                desc("done"),
            ],
        )
    }
    assert build.rebuild_targets(entries, {"ours", "ignored"}, set()) == ["libfoo-bin", "tool", "app", "done"]
    # A target an earlier run rebuilt is left out with its whole pkgbase
    assert build.rebuild_targets(entries, {"ours", "ignored"}, {"done", "libfoo-bin"}) == ["tool", "app"]


def test_newer_than_aur() -> None:
    # What --rebuild-all leaves out: a version newer than the AUR's (built from a changed PKGBUILD),
    # which aur sync --rebuild would downgrade; not a VCS package, whose pkgver() is newer as a rule
    entries = {
        entry.name: entry
        for entry in map(
            unneeded.parse_desc,
            [
                desc("ahead", version="0.2.48-1"),
                desc("same", version="1.0-1"),
                desc("behind", version="1.0-1"),
                desc("tool-git", version="1.2.r50.gabc-1"),
                desc("gone", version="3-1"),
            ],
        )
    }
    aur = {"ahead": "0.2.45-1", "same": "1.0-1", "behind": "1.1-1", "tool-git": "1.2.r10.gdef-1"}
    asked: list[str] = []

    def query(kind: str, names: Sequence[str], by: str | None) -> list[dict[str, Any]]:
        assert (kind, by) == ("info", None)
        asked.extend(names)
        return [{"Name": name, "Version": aur[name]} for name in names if name in aur]

    assert build.newer_than_aur(entries, list(entries), query) == {"ahead": "0.2.48-1"}
    assert "tool-git" not in asked


def test_ignored() -> None:
    assert build.ignored(["-cCn", "--ignore", "a,b", "--ignore=c", "--no-view", "--ignore"]) == {
        "a",
        "b",
        "c",
    }


def test_rebuild_aur_goes_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # A target that fails doesn't stop the others; the progress file keeps the rebuilt ones for the
    # next run, and goes once a run rebuilds them all
    calls: list[str] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command[-1])
        return subprocess.CompletedProcess(command, 1 if command[-1] == "broken" else 0)

    monkeypatch.setattr(subprocess, "run", run)
    progress = tmp_path / "rebuild-all-aur"
    assert build.rebuild_aur(["aur", "sync"], ["a", "broken", "b"], ["-n"], progress, lambda: True) == 1
    assert calls == ["a", "broken", "b"]
    assert progress.read_text().split() == ["a", "b"]
    assert build.rebuild_aur(["aur", "sync"], ["c"], [], progress, lambda: True) == 0
    assert not progress.exists()


def test_rebuild_aur_waits_for_the_aur(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # A target that fails while the AUR doesn't answer (an outage of the network or DNS) is tried
    # again once it answers, instead of failing every target after it within seconds
    online = iter([False, False, True])
    calls: list[str] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command[-1])
        return subprocess.CompletedProcess(command, 2 if len(calls) == 1 else 0)

    monkeypatch.setattr(subprocess, "run", run)
    progress = tmp_path / "rebuild-all-aur"
    waits: list[float] = []
    assert (
        build.rebuild_aur(["aur", "sync"], ["a", "b"], [], progress, lambda: next(online), waits.append) == 0
    )
    assert calls == ["a", "a", "b"]
    assert waits == [60, 60]


def test_rebuild_aur_gives_up_on_the_aur(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # After an hour without the AUR it stops, keeping what it rebuilt for the next run
    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0 if command[-1] == "a" else 2)

    monkeypatch.setattr(subprocess, "run", run)
    progress = tmp_path / "rebuild-all-aur"
    waits: list[float] = []
    assert build.rebuild_aur(["aur", "sync"], ["a", "b", "c"], [], progress, lambda: False, waits.append) == 1
    assert len(waits) == 60
    assert progress.read_text().split() == ["a"]
