"""Every write to the system repository and its state, as one change (docs/design/library.md, Who owns
what): package files to add, packages to remove, the files the database doesn't list to clean up,
and the state's updates (reviews, VCS revisions, explicit packages).

A change is built and signed by the person who runs pkgkiln: the packages carry their signatures
before the change exists. Applying it is the only privileged part: under repo-add's lock it puts the
files in place, writes the database, signed, and saves the state. Whoever can write the repository
applies it in-process, as an owning user (the aurutils user) does; for a repository that belongs to
root, pkgkiln writes the change to a staging folder and applies it with sudo pkgkiln repo commit,
which only the installed package's code runs.
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pkgkiln import repodb, repokeys, system
from pkgkiln import signing as signing_module
from pkgkiln import system as system_side
from pkgkiln.build import PACKAGE_FILE, BuildError, SystemRepo, package_files, repo_filenames
from pkgkiln.repostate import RepoState
from pkgkiln.system import SYSTEM_STATE

MANIFEST = "change.json"
PACMAN_CONF = Path("/etc/pacman.conf")
# What a repository may be called: a section of pacman.conf, a file and part of a URL
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*$")


@dataclass
class Change:
    """A change of a repository and its state, applied in one go."""

    repository: str
    # Package files, each with its signature next to it (<file>.sig) when the repository is signed
    add: list[Path] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)
    # Delete the files of the versions add replaces (repo-add -R)
    remove_replaced: bool = False
    # Delete the files the database doesn't list (repo clean)
    clean: bool = False
    # By pkgbase: the commit approved and the AUR's maintainers then (review); who approved is added
    reviewed: dict[str, dict[str, Any]] = field(default_factory=dict)
    vcs: dict[str, dict[str, str]] = field(default_factory=dict)
    explicit: list[str] = field(default_factory=list)
    dependency: list[str] = field(default_factory=list)
    # Drop the explicit marks of packages the database doesn't have after the change
    forget_missing: bool = False
    # Who made the change, recorded with the reviews
    by: str = ""
    # Generate the repository's key with this user ID, if it has none yet (repo init)
    create_key: str = ""
    # Signers to add, by fingerprint, with their armoured public keys, and to remove (repo signers)
    signers_add: dict[str, str] = field(default_factory=dict)
    signers_remove: list[str] = field(default_factory=list)
    # New signatures of packages that are there, base64, by file name (repo resign)
    signatures: dict[str, str] = field(default_factory=dict)
    # Serve the repository (repo publish): its URL and grace period
    publish: dict[str, Any] = field(default_factory=dict)
    # The armoured key a repository without a key of its own is signed with, for repo publish
    public_key: str = ""
    # Move the repository to root (repo migrate): its owner's state folder, copied to the system's
    migrate: str = ""
    # Its new name (repo migrate --name), and its new folder with --folder
    rename: str = ""
    folder: str = ""
    # The folder to create the repository in, which pacman.conf doesn't have yet (repo init)
    create: str = ""

    def manifest(self) -> dict[str, Any]:
        return {
            "repository": self.repository,
            "add": [str(path) for path in self.add],
            "remove": self.remove,
            "remove_replaced": self.remove_replaced,
            "clean": self.clean,
            "reviewed": self.reviewed,
            "vcs": self.vcs,
            "explicit": self.explicit,
            "dependency": self.dependency,
            "forget_missing": self.forget_missing,
            "by": self.by,
            "create_key": self.create_key,
            "signers_add": self.signers_add,
            "signers_remove": self.signers_remove,
            "signatures": self.signatures,
            "publish": self.publish,
            "public_key": self.public_key,
            "migrate": self.migrate,
            "rename": self.rename,
            "folder": self.folder,
            "create": self.create,
        }

    @classmethod
    def from_manifest(cls, data: dict[str, Any]) -> Change:
        # From a newer pkgkiln, such as a checkout's: left out, the change would seem to have worked
        if unknown := sorted(key for key, value in data.items() if value and key not in cls("").manifest()):
            raise BuildError(
                f"The installed pkgkiln is too old for this change ({', '.join(unknown)}), nothing was "
                "changed: upgrade it first"
            )
        return cls(
            repository=str(data["repository"]),
            add=[Path(path) for path in data.get("add", [])],
            remove=list(data.get("remove", [])),
            remove_replaced=bool(data.get("remove_replaced", False)),
            clean=bool(data.get("clean", False)),
            reviewed={base: dict(entry) for base, entry in data.get("reviewed", {}).items()},
            vcs={base: dict(sources) for base, sources in data.get("vcs", {}).items()},
            explicit=list(data.get("explicit", [])),
            dependency=list(data.get("dependency", [])),
            forget_missing=bool(data.get("forget_missing", False)),
            by=str(data.get("by", "")),
            create_key=str(data.get("create_key", "")),
            signers_add={str(key): str(text) for key, text in data.get("signers_add", {}).items()},
            signers_remove=list(data.get("signers_remove", [])),
            signatures={str(name): str(text) for name, text in data.get("signatures", {}).items()},
            publish=dict(data.get("publish", {})),
            public_key=str(data.get("public_key", "")),
            migrate=str(data.get("migrate", "")),
            rename=str(data.get("rename", "")),
            folder=str(data.get("folder", "")),
            create=str(data.get("create", "")),
        )


@dataclass
class Result:
    """What applying a change did."""

    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    cleaned: list[Path] = field(default_factory=list)
    # How many packages got a new signature (repo resign)
    signed: int = 0


def person() -> str:
    """Who runs pkgkiln: the user sudo was called by, else the running one."""
    return os.environ.get("SUDO_USER") or getpass.getuser()


def database_signer(system: SystemRepo, state: RepoState) -> Callable[[Path], None] | None:
    """What signs the database: the repository's key once it has one (repo init); else, as before
    the repositories had keys of their own, the person's key in-process, nothing for an unsigned
    one."""
    if state.key:
        return lambda path: repokeys.sign(state.keyring, state.key, path)
    if not system.signed():
        return None
    if os.geteuid() == 0:
        raise BuildError(
            f"The database of {system.name} is signed, but the repository has no key of its own to sign "
            "it with as root: repo init gives it one"
        )
    return signing_module.sign


def trust_locally(armoured: str, fingerprints: list[str]) -> None:
    """Add keys to pacman's keyring of this host and sign them locally, as repo use does on a client:
    the repository's own key, which signs its database from now on, and its signers, whose packages
    pacman checks with SigLevel = Required TrustedOnly."""
    with tempfile.NamedTemporaryFile("w", suffix=".asc", prefix="pkgkiln-") as file:
        file.write(armoured)
        file.flush()
        subprocess.run(["pacman-key", "--add", file.name], check=True, stdout=subprocess.DEVNULL)
    for fingerprint in fingerprints:
        subprocess.run(["pacman-key", "--lsign-key", fingerprint], check=True, stdout=subprocess.DEVNULL)


def update_keys(change: Change, system: SystemRepo, state: RepoState) -> None:
    """The repository's key and its signers: generated, imported and certified, or removed."""
    if change.create_key and not state.key:
        state.key = repokeys.generate(state.keyring, change.create_key)
    for fingerprint, armoured in change.signers_add.items():
        if fingerprint not in repokeys.import_key(state.keyring, armoured):
            raise BuildError(f"The key given for the signer {fingerprint} is another one")
        if state.key:
            repokeys.certify(state.keyring, state.key, fingerprint)
        if fingerprint not in state.signers:
            state.signers.append(fingerprint)
    for fingerprint in change.signers_remove:
        if fingerprint in state.signers:
            state.signers.remove(fingerprint)
            repokeys.remove(state.keyring, fingerprint)
    created = ([state.key] if change.create_key and state.key else []) + list(change.signers_add)
    if created and os.geteuid() == 0:
        trust_locally(repokeys.export(state.keyring, created), created)
    changed = change.create_key or change.signers_add or change.signers_remove
    if state.key and (changed or not state.public_keys.exists()):
        # Readable by everyone, unlike the keyring: repo signers export and repo publish need no rights
        state.path.parent.mkdir(parents=True, exist_ok=True)
        state.public_keys.write_text(repokeys.export(state.keyring, [state.key, *state.signers]))
        state.public_keys.chmod(0o644)
    published = system.root / f"{system.name}.asc"
    if state.key and state.published and published.is_file():
        # What clients fetch (repo use) goes with it, or they'd still trust a signer who is gone
        keys = state.public_keys.read_text()
        if published.read_text() != keys:
            published.write_text(keys)


def check_signed(system: SystemRepo, state: RepoState, targets: list[Path]) -> None:
    """With signers, each package added has to be signed by one of them; checked on the copy in the
    repository's folder, which removes the copies when one isn't."""
    if not state.signers:
        return
    for target in targets:
        if repokeys.signer_of(state.keyring, target) not in state.signers:
            for copied in targets:
                for path in (copied, Path(f"{copied}.sig")):
                    path.unlink(missing_ok=True)
            raise BuildError(f"{target.name} isn't signed by a signer of {system.name} (repo signers)")


def resign(change: Change, system: SystemRepo, state: RepoState) -> None:
    """Replace signatures of packages the repository has (repo resign), all of them or none: each file
    has to be the one the database lists, by its checksum, and its new signature a signer's."""
    listed = {
        package.field("FILENAME"): package for package in repodb.Database.load(system.db).packages.values()
    }
    signatures = {}
    with tempfile.TemporaryDirectory(prefix="pkgkiln-resign-") as folder:
        for name, encoded in change.signatures.items():
            path = system.root / name
            if name not in listed or not PACKAGE_FILE.match(name) or not path.is_file():
                raise BuildError(f"{name} isn't a package of {system.name}")
            if repodb.checksum(path) != listed[name].field("SHA256SUM"):
                raise BuildError(f"{name} isn't the file the database of {system.name} lists")
            if listed[name].field("PGPSIG"):
                raise BuildError(f"The database of {system.name} has the signatures itself (PGPSIG)")
            # Checked next to a link to the package, before anything changes
            link = Path(folder) / name
            link.symlink_to(path)
            signatures[name] = base64.b64decode(encoded, validate=True)
            Path(f"{link}.sig").write_bytes(signatures[name])
            if repokeys.signer_of(state.keyring, link) not in state.signers:
                raise BuildError(f"{name} isn't signed by a signer of {system.name} (repo signers)")
    for name, signature in signatures.items():
        temporary = system.root / f".tmp.{name}.sig"
        temporary.write_bytes(signature)
        temporary.chmod(0o644)
        temporary.replace(system.root / f"{name}.sig")


def publish(change: Change, system: SystemRepo, state: RepoState) -> None:
    """Serve the repository: its URL and grace period, the pacman.conf section of its clients and the
    public keys they need, next to its database: the repository's key and its signers', certified by
    it, else the key a repository without one is signed with."""
    from pkgkiln.repos import pacman_section  # here: repos imports this module

    state.publish = change.publish
    (system.root / f"{system.name}.conf").write_text(pacman_section(system.name, str(change.publish["url"])))
    keys = state.public_keys.read_text() if state.key else change.public_key
    if keys:
        (system.root / f"{system.name}.asc").write_text(keys)


def drop_files(system: SystemRepo, state: RepoState, filenames: list[str]) -> None:
    """Delete the files (and signatures) of packages the database no longer lists, or with a served
    repository (repo publish) record them for repo clean, which deletes them after the grace period:
    clients use the database they synced last, and would get 404s otherwise."""
    if state.published:
        now = time.time()
        for filename in filenames:
            state.unlisted.setdefault(filename, now)
        return
    for filename in filenames:
        for path in (system.root / filename, system.root / f"{filename}.sig"):
            path.unlink(missing_ok=True)


def clean(system: SystemRepo, state: RepoState) -> list[Path]:
    """Delete the package files and signatures the database doesn't list: those of versions an
    earlier add replaced without -R, or before its file could go. Only files older than the database:
    an add copies a package in before the database lists it. Called under the lock."""
    now = time.time()
    removed = []
    listed = repo_filenames(system.db)
    database_time = system.db.stat().st_mtime
    # A served repository's files go once they've been unlisted for its grace period
    for name in [name for name in state.unlisted if name in listed]:
        del state.unlisted[name]
    signatures = [file.with_suffix("") for file in system.root.glob("*.pkg.tar*.sig")]
    for file in sorted({*package_files(system.root), *(s for s in signatures if PACKAGE_FILE.match(s.name))}):
        if file.name in listed:
            continue
        if state.published:
            since = state.unlisted.setdefault(file.name, now)
            if now - since < state.grace:
                continue
            del state.unlisted[file.name]
        for path in (file, Path(f"{file}.sig")):
            if path.exists() and path.stat().st_mtime < database_time:
                path.unlink()
                removed.append(path)
    return removed


def put(file: Path, target: Path) -> None:
    """Copy a file into the repository, readable by everyone, in one step: writing over one that's
    there would keep its permissions, and a client could download half of it."""
    temporary = target.with_name(f".{target.name}.new")
    shutil.copyfile(file, temporary)
    temporary.chmod(0o644)
    temporary.replace(target)


def make_readable(folder: Path) -> None:
    """Let everyone read the packages and signatures of a repository that belongs to root, also those
    an earlier owner's umask kept from it: pacman's download user and a web server read them."""
    for path in folder.glob("*.pkg.tar*"):
        if not path.is_symlink() and (mode := path.stat().st_mode) & 0o444 != 0o444:
            path.chmod(mode & 0o777 | 0o444)


def left_over(database: repodb.Database, root: Path, added: list[str]) -> list[str]:
    """The packages new builds leave behind: of a pkgbase just added, in an older version than its,
    without a file. Its PKGBUILD doesn't build them any more (a split package dropped, a -debug
    package without debug symbols now), so sync would build it again each time for the missing file.
    One whose file is still there stays: it can be installed."""
    versions = {
        package.field("BASE") or package.name: package.version
        for package in (database.packages[name] for name in added)
    }
    return sorted(
        name
        for name, package in database.packages.items()
        if name not in added
        and (version := versions.get(package.field("BASE") or name))
        and repodb.vercmp(package.version, version) < 0
        and not (root / package.field("FILENAME")).exists()
    )


def apply(change: Change, system: SystemRepo) -> Result:
    """Apply a change, the privileged part, under repo-add's lock: the files and the database, then
    the state. Not over a newer version (repo-add --prevent-downgrade), but for a changed edit."""
    if change.create:
        return create(change, system)
    # The state too is read under the lock, or of two changes at once the later would undo the other's
    with system.locked():
        result = Result()
        if change.migrate:
            migrate(system, Path(change.migrate))
        state = RepoState.load(system.name)
        update_keys(change, system, state)
        signed = system.signed() or bool(state.key)
        for file in change.add:
            if not PACKAGE_FILE.match(file.name):
                raise BuildError(f"Not a package file: {file}")
            if signed and not Path(f"{file}.sig").is_file():
                raise BuildError(f"The database of {system.name} is signed, {file.name} isn't")
        if change.add or change.remove:
            copied = []
            for file in change.add:
                target = system.root / file.name
                put(file, target)
                signature = Path(f"{file}.sig")
                if signature.is_file():
                    put(signature, Path(f"{target}.sig"))
                else:
                    # One of an earlier build of the same file wouldn't match it
                    Path(f"{target}.sig").unlink(missing_ok=True)
                copied.append(target)
            check_signed(system, state, copied)
            database = repodb.Database.load(system.db)
            replaced = []
            for target in copied:
                package = repodb.from_file(target)
                old = database.packages.get(package.name)
                # Older on purpose, where a person dropped or changed an edit that raised the version
                edited = state.reviewed.get(package.field("BASE") or package.name, {}).get("unbuilt")
                if database.add(package, prevent_downgrade=not edited):
                    result.added.append(package.name)
                    filename = old.field("FILENAME") if old else ""
                    if filename and filename != target.name:
                        replaced.append(filename)
            for name in left_over(database, system.root, result.added):
                database.remove(name)
                state.mark_dependency([name])
                result.removed.append(name)
                print(f"{name}: dropped, its PKGBUILD doesn't build it any more and its file is gone")
            dropped = []
            for name in change.remove:
                if (gone := database.remove(name)) is not None:
                    result.removed.append(name)
                    if filename := gone.field("FILENAME"):
                        dropped.append(filename)
            database.write(database_signer(system, state))
            drop_files(system, state, dropped + (replaced if change.remove_replaced else []))
        elif change.create_key and state.key and not system.signed():
            # A new key signs the database right away, so clients can check it from now on
            database = repodb.Database.load(system.db)
            database.write(database_signer(system, state))
        if change.signatures:
            resign(change, system, state)
            result.signed = len(change.signatures)
        if change.clean:
            result.cleaned = clean(system, state)
        if change.publish:
            publish(change, system, state)
        if (SYSTEM_STATE / system.name).is_dir():
            make_readable(system.root)
        for base, entry in change.reviewed.items():
            state.reviewed[base] = {**entry, **({"by": change.by} if change.by else {})}
        state.vcs.update(change.vcs)
        state.mark_explicit(change.explicit)
        state.mark_dependency(change.dependency)
        if change.forget_missing:
            state.forget_missing(read_entries(system))
        state.save()
        if change.rename or change.folder:
            rename(system, state, change.rename or system.name, change.folder)
        return result


def read_entries(system: SystemRepo) -> dict[str, Any]:
    from pkgkiln.unneeded import read_database  # here: only forget_missing needs it

    return dict(read_database(system.db))


def migrate(system: SystemRepo, owners_state: Path) -> None:
    """Move a repository to root (docs/design/library.md, Who owns what): its owner's state folder
    copied to the system's, the repository's folder and files given to root. Root's side of repo
    migrate, before the rest of its change gives the repository its key."""
    target = SYSTEM_STATE / system.name
    if target.exists():
        raise BuildError(f"{system.name} belongs to root already ({target})")
    if not (owners_state / "state.json").is_file():
        raise BuildError(f"No state of {system.name} in {owners_state}")
    shutil.copytree(owners_state, target, symlinks=True)
    as_root = os.geteuid() == 0
    for path in [target, *target.rglob("*")]:
        if as_root:
            os.chown(path, 0, 0, follow_symlinks=False)
        if path.is_symlink():
            continue
        # The keyring only root's, as gpg wants it; the rest readable by everyone
        in_keyring = "keyring" in path.relative_to(target).parts
        path.chmod((0o700 if path.is_dir() else 0o600) if in_keyring else (0o755 if path.is_dir() else 0o644))
    if as_root:
        for path in [system.root, *system.root.iterdir()]:
            os.chown(path, 0, 0, follow_symlinks=False)


def create(change: Change, system: SystemRepo) -> Result:
    """Create a repository of root's: its folder, its state, and an empty database its new key signs.
    pacman.conf gets it last, once pacman can use it; if anything fails, nothing of it stays."""
    name, root, state = system.name, system.root, SYSTEM_STATE / system.name
    check_name(name)
    if not root.is_absolute():
        raise BuildError(f"{root} isn't an absolute path")
    if state.exists() or list(root.glob(f"{name}.db*")):
        raise BuildError(f"There is a repository {name} already ({state if state.exists() else root})")
    conf = PACMAN_CONF.resolve()
    text = with_section(conf.read_text(), name, root)
    made = [path for path in (root, *root.parents) if not path.exists()]
    try:
        root.mkdir(mode=0o755, parents=True, exist_ok=True)
        state.mkdir(mode=0o755, parents=True)
        result = apply(replace(change, create=""), system)
        write_conf(conf, text)
    except BaseException:
        shutil.rmtree(state, ignore_errors=True)
        for path in root.glob(f"{name}.*"):
            path.unlink()
        for path in made:
            path.rmdir()
        raise
    return result


def check_name(name: str) -> None:
    """Refuse what pacman.conf, a file or a URL can't have as a repository's name."""
    if not NAME.match(name) or name in ("local", "options"):
        raise BuildError(f"{name} isn't a name for a repository")


def with_section(conf: str, name: str, folder: Path) -> str:
    """A pacman.conf with the section of a new repository before all others, so its packages win,
    above the comment of the one that was first."""
    lines = conf.splitlines(keepends=True)
    headers = [(index, m[1]) for index, line in enumerate(lines) if (m := re.match(r"\s*\[(.+?)\]", line))]
    if name in (header for _, header in headers):
        raise BuildError(f"{PACMAN_CONF} has a section [{name}] already")
    first = next((index for index, header in headers if header != "options"), len(lines))
    while first and lines[first - 1].startswith("#"):
        first -= 1
    before = "".join(lines[:first])
    before += "" if not before or before.endswith("\n") else "\n"
    server = f"file://{urllib.parse.quote(str(folder))}"
    section = f"[{name}]\nSigLevel = Required TrustedOnly\nServer = {server}\n\n"
    return before + section + "".join(lines[first:])


def write_conf(conf: Path, text: str) -> None:
    """Replace pacman.conf in one step, with its permissions."""
    temporary = conf.with_name(f".{conf.name}.pkgkiln")
    temporary.write_text(text)
    shutil.copystat(conf, temporary)
    os.replace(temporary, conf)


def renamed_section(conf: str, old: str, new: str, folder: Path | None) -> str:
    """A pacman.conf with a repository's section renamed, and its file:// server in the new folder."""
    parts = re.split(r"(?m)^(?=[ \t]*\[)", conf)
    header = re.compile(rf"[ \t]*\[{re.escape(old)}\]")
    sections = [index for index, part in enumerate(parts) if header.match(part)]
    if len(sections) != 1:
        raise BuildError(f"{PACMAN_CONF} doesn't have one section [{old}] of its own, but {len(sections)}")
    section = header.sub(f"[{new}]", parts[sections[0]], count=1)
    if folder is not None:
        server = re.compile(r"(?m)^([ \t]*Server[ \t]*=[ \t]*)file://.*$")
        section, found = server.subn(lambda m: f"{m[1]}file://{urllib.parse.quote(str(folder))}", section)
        if found != 1:
            raise BuildError(f"The section [{old}] of {PACMAN_CONF} doesn't have one file:// server")
    parts[sections[0]] = section
    return "".join(parts)


def rename(system: SystemRepo, state: RepoState, name: str, folder: str) -> None:
    """Give a repository that belongs to root another name, and with folder another folder: its
    database, its state, and its section of pacman.conf, by which everything finds it. The signatures
    stay valid, they don't cover names. A served one keeps its old names as links, for the clients
    that still use them. Everything is checked before anything is changed."""
    old, target = system.name, Path(folder) if folder else system.root
    check_name(name)
    if not system_side.system_repository(old):
        raise BuildError(f"{old} doesn't belong to root yet")
    if name == old and target == system.root:
        raise BuildError(f"{old} is called that already, in {system.root}")
    state_folder, staged = SYSTEM_STATE / old, system_side.staging(old)
    if name != old and ((SYSTEM_STATE / name).exists() or list(system.root.glob(f"{name}.db*"))):
        raise BuildError(f"There is a repository {name} already")
    if staged.is_dir() and package_files(staged):
        raise BuildError(f"Builds wait in {staged}: publish them first (pkgkiln sync)")
    if not target.is_absolute():
        raise BuildError(f"{target} isn't an absolute path")
    # The same folder at two places, a mount of its own, needs only the new one in pacman.conf
    moves = not (target.exists() and target.samefile(system.root))
    if moves and target.exists():
        raise BuildError(f"{target} is there already")
    if moves and (system.root.is_mount() or target.parent.stat().st_dev != system.root.stat().st_dev):
        raise BuildError(
            f"{system.root} is a mount, or {target} on another file system: mount it at {target} as well first"
        )
    conf = PACMAN_CONF.resolve()
    text = renamed_section(conf.read_text(), old, name, target if folder else None)

    root = system.root
    if name != old:
        for path in sorted(root.glob(f"{old}.*")):
            rest = path.name.removeprefix(old)
            if not re.fullmatch(r"\.(db|files)(\.tar(\.\w+)?)?(\.sig)?|\.asc", rest):
                continue  # .old, .conf and the lock
            if path.is_symlink():
                (root / f"{name}{rest}").symlink_to(str(path.readlink()).replace(old, name, 1))
            else:
                os.link(path, root / f"{name}{rest}")
    if state.published:
        url = str(state.publish["url"]).rstrip("/")
        if moves and url.endswith(f"/{root.name}"):
            url = f"{url.removesuffix(root.name)}{target.name}"
        state.publish["url"] = url
        state.save()
    if name != old:
        os.rename(state_folder, SYSTEM_STATE / name)
    if moves:
        os.rename(root, target)
        if state.published:
            root.symlink_to(os.path.relpath(target, root.parent))
    write_conf(conf, text)

    # From here on it goes by its new name; what is left of the old one
    if name != old:
        for path in sorted(target.glob(f"{old}.*")):
            path.unlink()
        if state.published:
            for ending in (".db", ".db.sig", ".files", ".files.sig", ".asc"):
                if (target / f"{name}{ending}").exists():
                    (target / f"{old}{ending}").symlink_to(f"{name}{ending}")
        shutil.rmtree(staged, ignore_errors=True)
        system_side.summary_file(old).unlink(missing_ok=True)
    if state.published:
        from pkgkiln.repos import pacman_section  # here: repos imports this module

        (target / f"{name}.conf").write_text(pacman_section(name, str(state.publish["url"])))
    # The lock, which is taken by the old path
    (target / f"{system.db.name}.lck").unlink(missing_ok=True)


def new_repository(name: str, folder: Path) -> SystemRepo:
    """A repository that is about to be created, with the names its database will have."""
    return SystemRepo(name, folder, folder / f"{name}.db.tar.zst")


def writable(system: SystemRepo) -> bool:
    """Whether the running user can apply a change itself: the repository's folder and its state's."""
    state = RepoState.load(system.name).path.parent
    folder = state if state.exists() else next(p for p in state.parents if p.exists())
    return os.access(system.root, os.W_OK) and os.access(folder, os.W_OK)


def sign_packages(files: list[Path]) -> None:
    """Sign package files as the person running pkgkiln, before the change: <file>.sig next to each.

    The builds before it can take hours, and the prompt for the passphrase gives up after a minute: on
    a terminal it's asked again once there's someone there."""
    terminal = sys.stdin.isatty() and sys.stderr.isatty()
    if terminal:
        # Where to ask: a command over ssh has no shell configuration that sets it
        os.environ.setdefault("GPG_TTY", os.ttyname(sys.stdin.fileno()))
    for file in files:
        while True:
            try:
                signing_module.sign(file)
                break
            except subprocess.CalledProcessError:
                if not terminal:
                    raise
                # The bell, for whoever left the terminal to build
                print(f"\a{file.name} isn't signed.", file=sys.stderr)
                answer = input("Enter to try again, q to stop (the builds are kept): ")
                if answer.strip().lower().startswith("q"):
                    raise


def commit(change: Change, system: SystemRepo | None = None) -> Result:
    """Apply a change: in-process where the running user can write the repository, else through sudo
    pkgkiln repo commit, with the change written to a staging folder."""
    system = system or SystemRepo.find(change.repository)
    change.by = change.by or person()
    # A move to root is root's to apply, whoever owns the repository now
    if not change.create and writable(system) and not change.migrate:
        return apply(change, system)
    with tempfile.TemporaryDirectory(prefix="pkgkiln-change-") as staging:
        folder = Path(staging)
        # Readable by root's side, which reads the files it adds from here
        folder.chmod(0o755)
        staged = []
        for file in change.add:
            shutil.copyfile(file, folder / file.name)
            if Path(f"{file}.sig").is_file():
                shutil.copyfile(f"{file}.sig", folder / f"{file.name}.sig")
            staged.append(folder / file.name)
        manifest = {**change.manifest(), "add": [path.name for path in staged]}
        (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        subprocess.run([*sudo(), "/usr/bin/pkgkiln", "repo", "commit", str(folder)], check=True)
    return Result(added=[], removed=[], cleaned=[])


def sudo() -> list[str]:
    """How to run as root: $AUR_PACMAN_AUTH, as for aurutils, else sudo."""
    return system.sudo()


def run_commit(staging: Path) -> int:
    """repo commit STAGING, root's side: apply the change of a staging folder to its repository,
    which pacman's configuration names; the files it adds are those of the folder."""
    if os.geteuid() == 0 and not installed_module():
        print(
            "pkgkiln repo commit runs as root only from the installed package, not from a checkout",
            file=sys.stderr,
        )
        return 1
    data = json.loads((staging / MANIFEST).read_text())
    try:
        change = Change.from_manifest(data)
        # Only the staging folder's own files, whatever paths the manifest names
        change.add = [staging / Path(name).name for name in data.get("add", [])]
        change.by = str(data.get("by", "")) or person()
        if change.create:
            system = new_repository(change.repository, Path(change.create))
        else:
            system = SystemRepo.find(change.repository)
        result = apply(change, system)
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    print(
        f"{system.name}: added {len(result.added)}, removed {len(result.removed)}, "
        f"cleaned {len(result.cleaned)} files"
        + (f", replaced {result.signed} signatures" if result.signed else ""),
        file=sys.stderr,
    )
    return 0


def installed_module() -> bool:
    """Whether this code is the installed package's, never a checkout's (system.installed_module)."""
    return system.installed_module()
