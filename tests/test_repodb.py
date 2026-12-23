"""The database writer, against repo-add's databases for the same packages."""

import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from pkgkiln import repodb

needs_repo_add = pytest.mark.skipif(shutil.which("repo-add") is None, reason="needs repo-add (pacman)")


def package_file(folder: Path, name: str, version: str, **extra: list[str]) -> Path:
    """A package file of name and version, with a .PKGINFO, metadata files and a few paths."""
    lines = [
        f"pkgname = {name}",
        f"pkgbase = {extra.pop('base', [name])[0]}",
        f"pkgver = {version}",
        f"pkgdesc = {extra.pop('pkgdesc', [f'The   {name}  package'])[0]}",
        "url = https://example.org",
        "builddate = 1790000000",
        "packager = Someone <someone@example.org>",
        "size = 4096",
        "arch = x86_64",
        "license = MIT",
        "license = Apache-2.0",
    ]
    for key, values in extra.items():
        lines += [f"{key} = {value}" for value in values]
    files = {
        ".PKGINFO": "\n".join(lines) + "\n",
        ".BUILDINFO": "format = 2\n",
        ".MTREE": "mtree\n",
        f"usr/bin/{name}": "#!/bin/sh\n",
        f"usr/share/doc/{name}/README": "readme\n",
    }
    path = folder / f"{name}-{version}-x86_64.pkg.tar.zst"
    with tarfile.open(path, "w:zst") as archive:
        for directory in ("usr", "usr/bin", "usr/share", "usr/share/doc", f"usr/share/doc/{name}"):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for member, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(member)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def contents(database: Path) -> dict[str, str]:
    """The files of a database archive by path, and its folders as empty strings."""
    found = {}
    with tarfile.open(database) as archive:
        for member in archive:
            name = member.name.rstrip("/")
            content = archive.extractfile(member) if member.isfile() else None
            found[name] = content.read().decode() if content else ""
    return found


@pytest.fixture
def packages(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "packages"
    folder.mkdir()
    return [
        package_file(folder, "tool", "1.2-1", depend=["glibc", "zlib>=1.3"], provides=["tool-bin=1.2"]),
        package_file(folder, "lib", "0.9-2", base=["lib-split"], makedepend=["cmake"], checkdepend=["bats"]),
        package_file(
            folder, "docs", "3-1", optdepend=["tool: to run it"], conflict=["docs-git"], group=["g"]
        ),
    ]


def repository(tmp_path: Path, name: str, files: list[Path]) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    for file in files:
        shutil.copy(file, folder)
    return folder


@needs_repo_add
def test_add_matches_repo_add(tmp_path: Path, packages: list[Path]) -> None:
    theirs = repository(tmp_path, "theirs", packages)
    subprocess.run(
        ["repo-add", "-q", str(theirs / "r.db.tar.zst"), *(str(theirs / p.name) for p in packages)],
        check=True,
        env={**os.environ, "LANG": "C"},
        capture_output=True,
    )
    ours = repository(tmp_path, "ours", packages)
    database = repodb.Database.load(ours / "r.db.tar.zst")
    for file in packages:
        database.add(repodb.from_file(ours / file.name))
    with repodb.locked(database.path):
        database.write()
    for kind in ("db", "files"):
        assert contents(ours / f"r.{kind}.tar.zst") == contents(theirs / f"r.{kind}.tar.zst"), kind
        assert (ours / f"r.{kind}").readlink() == Path(f"r.{kind}.tar.zst")
    # Read back, it is the same again
    again = repodb.Database.load(ours / "r.db.tar.zst")
    assert {name: p.desc_text() for name, p in again.packages.items()} == {
        name: p.desc_text() for name, p in database.packages.items()
    }
    assert again.packages["tool"].files == [
        "usr/",
        "usr/bin/",
        "usr/bin/tool",
        "usr/share/",
        "usr/share/doc/",
        "usr/share/doc/tool/",
        "usr/share/doc/tool/README",
    ]


@needs_repo_add
def test_remove_matches_repo_remove(tmp_path: Path, packages: list[Path]) -> None:
    theirs = repository(tmp_path, "theirs", packages)
    ours = repository(tmp_path, "ours", packages)
    for folder in (theirs, ours):
        subprocess.run(
            ["repo-add", "-q", str(folder / "r.db.tar.zst"), *(str(folder / p.name) for p in packages)],
            check=True,
            capture_output=True,
        )
    subprocess.run(
        ["repo-remove", "-q", str(theirs / "r.db.tar.zst"), "lib"], check=True, capture_output=True
    )
    database = repodb.Database.load(ours / "r.db.tar.zst")
    assert database.remove("lib") is not None
    assert database.remove("lib") is None
    with repodb.locked(database.path):
        database.write()
    for kind in ("db", "files"):
        assert contents(ours / f"r.{kind}.tar.zst") == contents(theirs / f"r.{kind}.tar.zst"), kind
    # The previous archives stay as .old
    assert "lib-0.9-2/desc" in contents(ours / "r.db.tar.zst.old")


@needs_repo_add
def test_prevent_downgrade(tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    database = repodb.Database.load(folder / "r.db.tar.gz")
    assert database.add(repodb.from_file(package_file(folder, "tool", "2-1")))
    assert not database.add(repodb.from_file(package_file(folder, "tool", "1-1")), prevent_downgrade=True)
    assert database.packages["tool"].version == "2-1"
    assert database.add(repodb.from_file(package_file(folder, "tool", "1-1")))


def test_signing_and_the_signature_field(tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    file = package_file(folder, "tool", "1-1")
    Path(f"{file}.sig").write_bytes(b"\x01signature")
    # Only with include_signature, as repo-add --include-sigs
    assert repodb.from_file(file).field("PGPSIG") == ""
    assert repodb.from_file(file, include_signature=True).field("PGPSIG") == "AXNpZ25hdHVyZQ=="
    database = repodb.Database.load(folder / "r.db.tar.zst")
    database.add(repodb.from_file(file))
    signed: list[str] = []

    def sign(path: Path) -> None:
        signed.append(path.name)
        Path(f"{path}.sig").write_text("sig")

    with repodb.locked(database.path):
        database.write(sign)
    assert signed == [".tmp.r.db.tar.zst", ".tmp.r.files.tar.zst"]
    assert (folder / "r.db.tar.zst.sig").read_text() == "sig"
    assert (folder / "r.db.sig").readlink() == Path("r.db.tar.zst.sig")
    assert not list(folder.glob(".tmp.*"))
    # Written again unsigned, the signatures go
    with repodb.locked(database.path):
        database.write()
    assert not (folder / "r.db.tar.zst.sig").exists()
    assert not (folder / "r.db.sig").exists()


def test_lock(tmp_path: Path) -> None:
    database = tmp_path / "r.db.tar.zst"
    with repodb.locked(database):
        assert Path(f"{database}.lck").read_text() == f"{os.getpid()}\n"
        with (
            pytest.raises(repodb.DatabaseError, match="still there"),
            repodb.locked(database, wait=0, attempts=2),
        ):
            pass
    assert not Path(f"{database}.lck").exists()


def test_not_a_database_or_package(tmp_path: Path) -> None:
    with pytest.raises(repodb.DatabaseError, match="not a database"):
        repodb.Database.load(tmp_path / "r.tar.zst")
    bad = tmp_path / "bad.pkg.tar.zst"
    bad.write_bytes(b"nope")
    with pytest.raises(repodb.DatabaseError, match="not a package file"):
        repodb.from_file(bad)


@pytest.mark.parametrize("extension", ["", ".gz", ".bz2", ".xz", ".zst"])
def test_every_compression(tmp_path: Path, extension: str) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    database = repodb.Database.load(folder / f"r.db.tar{extension}")
    database.add(repodb.from_file(package_file(folder, "tool", "1-1")))
    with repodb.locked(database.path):
        database.write()
    again = repodb.Database.load(folder / f"r.db.tar{extension}")
    assert again.packages["tool"].desc_text() == database.packages["tool"].desc_text()
    assert again.packages["tool"].files == database.packages["tool"].files
