"""The packages of the aurutils repository nothing needs."""

import io
import tarfile
from pathlib import Path

from aur_packages import unneeded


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
