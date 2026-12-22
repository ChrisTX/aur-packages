"""A pacman repository's database, read and written here, in the format pacman and repo-add share
(docs/design/library.md, step 3).

The database is a tar archive (compressed by its extension) with a folder <name>-<version>/ per
package and its desc, the %FIELD% sections of the package's .PKGINFO and of the file; the files
database has each package's files list as well. <repo>.db and <repo>.files link to the archives, a
.sig next to each when signed, the previous archives kept as .old. Changes are made in memory and
written once, under repo-add's lock, so repo-add and this never write the same repository at once.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

# The fields of .PKGINFO that become a desc's, in the order repo-add writes them, with those of the
# file itself (FILENAME, CSIZE, SHA256SUM, PGPSIG) where they go; one value or many
DESC_ORDER = (
    ("FILENAME", None, False),
    ("NAME", "pkgname", False),
    ("BASE", "pkgbase", False),
    ("VERSION", "pkgver", False),
    ("DESC", "pkgdesc", False),
    ("GROUPS", "group", True),
    ("CSIZE", None, False),
    ("ISIZE", "size", False),
    ("SHA256SUM", None, False),
    ("PGPSIG", None, False),
    ("URL", "url", False),
    ("LICENSE", "license", True),
    ("ARCH", "arch", False),
    ("BUILDDATE", "builddate", False),
    ("PACKAGER", "packager", False),
    ("REPLACES", "replaces", True),
    ("CONFLICTS", "conflict", True),
    ("PROVIDES", "provides", True),
    ("DEPENDS", "depend", True),
    ("OPTDEPENDS", "optdepend", True),
    ("MAKEDEPENDS", "makedepend", True),
    ("CHECKDEPENDS", "checkdepend", True),
)

# The compressions of a database by its extension, as makepkg's compress.sh knows them
COMPRESSIONS = {".gz": "gz", ".xz": "xz", ".bz2": "bz2", ".zst": "zst"}


class DatabaseError(Exception):
    """A database or package that can't be read, or a lock that isn't released."""


@dataclass
class Package:
    """A package of a database: its desc as ordered sections, and its files list (None if unknown,
    e.g. a database without its files database)."""

    desc: list[tuple[str, list[str]]]
    files: list[str] | None = None

    def field(self, name: str) -> str:
        """The first value of a section, empty without it."""
        return next((values[0] for key, values in self.desc if key == name and values), "")

    @property
    def name(self) -> str:
        return self.field("NAME")

    @property
    def version(self) -> str:
        return self.field("VERSION")

    @property
    def folder(self) -> str:
        """Its folder in the archives: <name>-<version>."""
        return f"{self.name}-{self.version}"

    def desc_text(self) -> str:
        """The desc as repo-add writes it: each section, its values, an empty line."""
        return "".join(f"%{key}%\n" + "".join(f"{v}\n" for v in values) + "\n" for key, values in self.desc)

    def files_text(self) -> str:
        return "%FILES%\n" + "".join(f"{path}\n" for path in self.files or [])


def parse_desc(text: str) -> list[tuple[str, list[str]]]:
    """A desc's sections, in their order."""
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if match := re.fullmatch(r"%([A-Z0-9]+)%", line):
            sections.append((match[1], []))
        elif line and sections:
            sections[-1][1].append(line)
    return sections


def pkginfo(text: str) -> dict[str, list[str]]:
    """The values of a .PKGINFO, by key, with whitespace collapsed as repo-add does."""
    values: dict[str, list[str]] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values.setdefault(key.strip(), []).append(re.sub(r"\s+", " ", value.strip()))
    return values


def checksum(path: Path) -> str:
    """A package file's SHA256SUM, as the database has it."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def from_file(path: Path, include_signature: bool = False) -> Package:
    """The entry of a package file, as repo-add makes it: its .PKGINFO, its size and checksum, its
    signature with include_signature (repo-add --include-sigs), and its files (without the metadata
    files at the top, .PKGINFO, .MTREE and the like; folders with a slash, sorted bytewise)."""
    try:
        with tarfile.open(path) as archive:
            info_member = archive.extractfile(".PKGINFO")
            if info_member is None:
                raise DatabaseError(f"{path.name}: no .PKGINFO")
            info = pkginfo(info_member.read().decode())
            files = sorted(
                {
                    member.name + ("/" if member.isdir() and not member.name.endswith("/") else "")
                    for member in archive.getmembers()
                    if not member.name.startswith(".")
                },
                key=lambda name: name.encode(),
            )
    except (tarfile.TarError, KeyError) as error:
        raise DatabaseError(f"{path.name}: not a package file: {error}") from error
    if not info.get("pkgname") or not info.get("pkgver"):
        raise DatabaseError(f"{path.name}: its .PKGINFO lacks pkgname or pkgver")
    data = path.read_bytes()
    signature = Path(f"{path}.sig")
    own = {
        "FILENAME": [path.name],
        "CSIZE": [str(len(data))],
        "SHA256SUM": [hashlib.sha256(data).hexdigest()],
        "PGPSIG": [base64.b64encode(signature.read_bytes()).decode()]
        if include_signature and signature.exists()
        else [],
    }
    desc = []
    for section, key, many in DESC_ORDER:
        values = own[section] if key is None else info.get(key, [])
        values = values if many else values[:1]
        if values and any(values):
            desc.append((section, values))
    return Package(desc, files)


def compression(path: Path) -> str:
    """tarfile's mode suffix for a database's extension (.db.tar.zst: zst)."""
    if ".db.tar" not in path.name and ".files.tar" not in path.name:
        raise DatabaseError(f"{path.name}: not a database (<repo>.db.tar[.gz|.xz|.zst|…])")
    return COMPRESSIONS.get(path.suffix, "")


@contextmanager
def locked(database: Path, wait: float = 3, attempts: int = 200) -> Iterator[None]:
    """repo-add's lock of a database (its file with .lck), as repo-add takes it: created exclusively
    with the process's id; an existing one is waited for, as repo-add --wait-for-lock does, for up
    to ten minutes."""
    lock = Path(f"{database.absolute()}.lck")
    for attempt in range(attempts):
        try:
            descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            break
        except FileExistsError:
            if attempt == 0:
                print(f"Waiting for the lock of {database.name}, {lock}", file=sys.stderr)
            time.sleep(wait)
    else:
        raise DatabaseError(f"{lock} is still there: remove it if no repo-add holds it")
    try:
        os.write(descriptor, f"{os.getpid()}\n".encode())
        os.close(descriptor)
        yield
    finally:
        lock.unlink(missing_ok=True)


def sibling(database: Path, kind: str) -> Path:
    """The archive of the other database: the files one of <repo>.db.tar.zst, and back."""
    return database.with_name(re.sub(r"\.(db|files)\.tar", f".{kind}.tar", database.name, count=1))


@dataclass
class Database:
    """A repository's database: its archive (<repo>.db.tar…) and the packages, by name."""

    path: Path
    packages: dict[str, Package] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Database:
        """The database of an archive, with the files lists of its files database where it has one;
        empty if neither exists yet."""
        path = path.absolute()
        compression(path)
        database = cls(path)
        files: dict[str, list[str]] = {}
        files_path = sibling(path, "files")
        if files_path.exists():
            for folder, name, text in members(files_path):
                if name == "files":
                    files[folder] = [line for line in text.splitlines()[1:] if line]
        if path.exists():
            for folder, name, text in members(path):
                if name == "desc":
                    package = Package(parse_desc(text), files.get(folder))
                    database.packages[package.name] = package
        return database

    def add(self, package: Package, prevent_downgrade: bool = False) -> bool:
        """Add a package, replacing the entry of its name; with prevent_downgrade (repo-add -p) not
        over a newer version. Whether it was added."""
        current = self.packages.get(package.name)
        if prevent_downgrade and current and vercmp(current.version, package.version) > 0:
            print(
                f"{package.name}: {self.path.name} has the newer {current.version}, not adding {package.version}",
                file=sys.stderr,
            )
            return False
        self.packages[package.name] = package
        return True

    def remove(self, name: str) -> Package | None:
        """Take a package out, returning its entry, None if it isn't there."""
        return self.packages.pop(name, None)

    def write(self, sign: Callable[[Path], None] | None = None) -> None:
        """Write the database and the files database, each under a temporary name, signed with sign
        (which writes <file>.sig), then rotated into place as repo-add does: the previous archives
        and signatures to .old, the new ones renamed, the <repo>.db and <repo>.files links renewed.
        Under repo-add's lock, which the caller takes (locked)."""
        for kind in ("db", "files"):
            target = sibling(self.path, kind)
            temporary = target.with_name(f".tmp.{target.name}")
            Path(f"{temporary}.sig").unlink(missing_ok=True)
            temporary.write_bytes(self.archive(kind == "files", compression(target)))
            if sign:
                sign(temporary)
            if target.exists():
                old = target.with_name(f"{target.name}.old")
                old.unlink(missing_ok=True)
                os.link(target, old)
                signature = Path(f"{target}.sig")
                old_signature = Path(f"{old}.sig")
                old_signature.unlink(missing_ok=True)
                if signature.exists():
                    os.link(signature, old_signature)
            # The signature first, so a client never downloads a database with another's signature
            if Path(f"{temporary}.sig").exists():
                os.replace(f"{temporary}.sig", f"{target}.sig")
            else:
                Path(f"{target}.sig").unlink(missing_ok=True)
            os.replace(temporary, target)
            link = target.with_name(target.name.split(".tar", 1)[0])
            for path, points_to in ((link, target.name), (Path(f"{link}.sig"), f"{target.name}.sig")):
                path.unlink(missing_ok=True)
                if (target.parent / points_to).exists():
                    path.symlink_to(points_to)

    def archive(self, with_files: bool, compress: str) -> bytes:
        """The archive of the database, or of the files database with with_files."""
        buffer = io.BytesIO()
        now = int(time.time())
        with open_for_writing(buffer, compress) as archive:
            for package in sorted(self.packages.values(), key=lambda p: p.folder):
                folder = tarfile.TarInfo(package.folder)
                folder.type, folder.mode, folder.mtime = tarfile.DIRTYPE, 0o755, now
                archive.addfile(folder)
                texts = [("desc", package.desc_text())]
                if with_files:
                    texts.append(("files", package.files_text()))
                for name, text in texts:
                    data = text.encode()
                    member = tarfile.TarInfo(f"{package.folder}/{name}")
                    member.size, member.mode, member.mtime = len(data), 0o644, now
                    archive.addfile(member, io.BytesIO(data))
        return buffer.getvalue()


def open_for_writing(buffer: io.BytesIO, compress: str) -> tarfile.TarFile:
    """A tar archive written into buffer, compressed as compress says (compression)."""
    match compress:
        case "gz":
            return tarfile.open(fileobj=buffer, mode="w:gz")
        case "bz2":
            return tarfile.open(fileobj=buffer, mode="w:bz2")
        case "xz":
            return tarfile.open(fileobj=buffer, mode="w:xz")
        case "zst":
            return tarfile.open(fileobj=buffer, mode="w:zst")
    return tarfile.open(fileobj=buffer, mode="w")


def members(path: Path) -> Iterator[tuple[str, str, str]]:
    """The files of a database archive: (folder, file name, text)."""
    try:
        with tarfile.open(path) as archive:
            for member in archive:
                if member.isfile() and "/" in member.name:
                    folder, _, name = member.name.rstrip("/").rpartition("/")
                    content = archive.extractfile(member)
                    if content is not None:
                        yield folder, name, content.read().decode()
    except tarfile.TarError as error:
        raise DatabaseError(f"{path.name}: not a database: {error}") from error


def vercmp(a: str, b: str) -> int:
    """pacman's comparison of two versions: negative, zero or positive."""
    return int(subprocess.run(["vercmp", a, b], capture_output=True, text=True, check=True).stdout)
