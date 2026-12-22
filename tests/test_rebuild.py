"""Rebuilds from the packages' metadata: their build environments, sonames and Python folders."""

import io
import tarfile
from pathlib import Path

import pytest

from pkgkiln import rebuild
from pkgkiln.unneeded import Entry


def entry(
    name: str,
    version: str,
    builddate: int = 10,
    provides: list[str] | None = None,
    depends: list[str] | None = None,
    makedepends: list[str] | None = None,
) -> Entry:
    return Entry(
        name=name,
        base=name,
        version=version,
        filename=f"{name}.pkg.tar.zst",
        builddate=builddate,
        provides=provides or [],
        depends=depends or [],
        makedepends=makedepends or [],
    )


def cache(tmp_path: Path, environments: dict[str, dict[str, str]]) -> rebuild.BuildinfoCache:
    """The build environments, as if read from the package files (of entry's default build date)."""
    found = rebuild.BuildinfoCache(tmp_path / "buildinfo.json")
    found.data = {found.key(entry(name, "")): environment for name, environment in environments.items()}
    return found


def nothing(dependency: str) -> str | None:
    return None


def test_built_against_an_older_version(tmp_path: Path) -> None:
    entries = {
        "lib": entry("lib", "2-1", builddate=5),
        # deps is a selector: it depends on lib, app makedepends on it and copies lib in
        "deps": entry("deps", "1-1", builddate=5, depends=["lib"]),
        "app": entry("app", "1-1", makedepends=["deps"]),
        # tool needs lib only at runtime, which needs no rebuild
        "tool": entry("tool", "1-1", depends=["lib"]),
    }
    environments = {"app": {"lib": "1-1", "deps": "1-1"}, "tool": {"lib": "1-1"}, "deps": {}, "lib": {}}
    due = rebuild.due(entries, tmp_path, nothing, cache=cache(tmp_path, environments))
    assert due == {"app": "built against lib 1-1, the repository has 2-1"}


def test_rebuilt_since_and_ignored(tmp_path: Path) -> None:
    entries = {
        "lib": entry("lib", "1-1", builddate=20),
        "app": entry("app", "1-1", builddate=10, makedepends=["lib"]),
    }
    environments = {"app": {"lib": "1-1"}, "lib": {}}
    assert rebuild.due(entries, tmp_path, nothing, cache=cache(tmp_path, environments)) == {
        "app": "built against lib 1-1, built again since"
    }
    # A build dependency that never reaches the output
    assert (
        rebuild.due(entries, tmp_path, nothing, ignore={"app": ["lib"]}, cache=cache(tmp_path, environments))
        == {}
    )


def test_a_soname_nothing_provides(tmp_path: Path) -> None:
    entries = {
        "lib": entry("lib", "2-1", provides=["libfoo.so=2-64"]),
        "app": entry("app", "1-1", depends=["libfoo.so=1-64"]),
        "ok": entry("ok", "1-1", depends=["libfoo.so=2-64", "libc.so=6-64"]),
    }
    arch = {"libc.so=6-64": "core/glibc"}
    due = rebuild.due(entries, tmp_path, arch.get, cache=cache(tmp_path, {}))
    assert due == {"app": "links to libfoo.so=1-64, which nothing provides any more"}


def test_an_old_python_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rebuild, "python_folders", lambda database: {"tool-1-1": {"python3.13"}, "new-1-1": {"python3.14"}}
    )
    entries = {"tool": entry("tool", "1-1"), "new": entry("new", "1-1")}
    due = rebuild.due(
        entries,
        tmp_path,
        nothing,
        files_database=tmp_path / "aur.files",
        cache=cache(tmp_path, {}),
        python="python3.14",
    )
    assert due == {"tool": "has files in usr/lib/python3.13, Python is 3.14"}


def test_installed() -> None:
    text = "format = 2\ninstalled = dotnet-markdig-1.7.0-1-any\ninstalled = gcc-libs-15.2.1+r22-1-x86_64\n"
    assert rebuild.installed(text) == {"dotnet-markdig": "1.7.0-1", "gcc-libs": "15.2.1+r22-1"}


def test_a_rebuild_at_the_same_version_is_read_again(tmp_path: Path) -> None:
    """A rebuild has the file name of the build it replaces: with the build environment cached by name
    alone, it stayed due for ever."""

    def build(lib: str) -> None:
        text = f"format = 2\ninstalled = lib-{lib}-any\n".encode()
        with tarfile.open(tmp_path / "app.pkg.tar.zst", "w:zst") as archive:
            member = tarfile.TarInfo(".BUILDINFO")
            member.size = len(text)
            archive.addfile(member, io.BytesIO(text))

    def due(builddate: int) -> dict[str, str]:
        entries = {
            "lib": entry("lib", "2-1", builddate=5),
            "app": entry("app", "1-1", builddate=builddate, makedepends=["lib"]),
        }
        # A cache of each run's own, from the file the run before wrote
        found = rebuild.BuildinfoCache(tmp_path / "buildinfo.json")
        return rebuild.due(entries, tmp_path, nothing, cache=found)

    # Not readable (yet): not kept as built against nothing
    assert due(10) == {}
    build("1-1")
    assert due(10) == {"app": "built against lib 1-1, the repository has 2-1"}
    build("2-1")
    assert due(20) == {}


def test_a_missing_file(tmp_path: Path) -> None:
    entries = {"app": entry("app", "1-1"), "app-debug": entry("app-debug", "1-1"), "lib": entry("lib", "1-1")}
    entries["app-debug"].base = "app"
    due = rebuild.due(
        entries, tmp_path, nothing, cache=cache(tmp_path, {}), files=["app.pkg.tar.zst", "lib.pkg.tar.zst"]
    )
    assert due == {"app": "the file of app-debug is missing from the repository"}
    # Without the folder's files, nothing is said about them
    assert rebuild.due(entries, tmp_path, nothing, cache=cache(tmp_path, {})) == {}
