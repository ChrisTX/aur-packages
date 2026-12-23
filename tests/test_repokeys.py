"""The repository's key and its signers, with throwaway keyrings: repo init, signers, export,
checking the packages' signatures, and the keyring helpers."""

import base64
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from pkgkiln import build, commit, pacmanconf, repodb, repokeys, repos, signing
from pkgkiln.repostate import RepoState
from tests.test_repodb import package_file


@pytest.fixture
def homes(tmp_path: Path) -> Iterator[Path]:
    """A folder for keyrings, whose gpg agents are stopped afterwards."""
    folder = tmp_path / "keyrings"
    folder.mkdir()
    yield folder
    for home in folder.iterdir():
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=False)


@pytest.fixture
def person(homes: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The person running pkgkiln, with a key of their own in their (throwaway) keyring."""
    monkeypatch.delenv("GPGKEY", raising=False)
    home = homes / "person"
    fingerprint = repokeys.generate(home, "Alice <alice@example.org>")
    monkeypatch.setenv("GNUPGHOME", str(home))
    return fingerprint


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, homes: Path) -> Iterator[build.SystemRepo]:
    """An unsigned repository with one package, its state in a temporary folder."""
    root = tmp_path / "repo"
    root.mkdir()
    database = repodb.Database.load(root / "aur.db.tar.zst")
    database.add(repodb.from_file(package_file(root, "old", "1-1")))
    with repodb.locked(database.path):
        database.write()
    # A short path: without /run/user/<uid>, as in a chroot, gpg-agent puts its socket into the
    # keyring's folder, whose path a socket's name can't take past 107 characters, as pytest's are
    state = Path(tempfile.mkdtemp(prefix="pkgkiln-"))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    system = build.SystemRepo("aur", root, root / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: system))
    monkeypatch.setattr(repos, "local_repositories", lambda: {"aur": root})
    yield system
    subprocess.run(
        ["gpgconf", "--homedir", str(RepoState.load("aur").keyring), "--kill", "gpg-agent"], check=False
    )
    shutil.rmtree(state)


def test_helpers(homes: Path) -> None:
    repo, alice, client = homes / "repo", homes / "alice", homes / "client"
    key = repokeys.generate(repo, "aur repository (pkgkiln)")
    signer = repokeys.generate(alice, "Alice <alice@example.org>")
    assert repokeys.import_key(repo, repokeys.export(alice, [signer])) == [signer]
    repokeys.certify(repo, key, signer)
    package = homes / "x-1-1-any.pkg.tar.zst"
    package.write_bytes(b"package")
    repokeys.sign(alice, signer, package)
    assert repokeys.signer_of(repo, package) == signer
    package.write_bytes(b"tampered")
    assert repokeys.signer_of(repo, package) is None
    # A client checks the signer by the repository's fingerprint alone
    assert sorted(repokeys.import_key(client, repokeys.export(repo, [key, signer]))) == sorted([key, signer])
    assert repokeys.certified_by(client, key, signer)
    assert not repokeys.certified_by(client, signer, key)


def test_init_signs_the_database_and_exports_the_keys(system: build.SystemRepo, person: str) -> None:
    assert repos.run_init("") == 0
    state = RepoState.load("aur")
    assert state.key and state.signers == [person]
    # The database is signed by the repository's key right away
    assert repokeys.signer_of(state.keyring, system.db) == state.key
    # The public keys, readable by everyone, with the signer certified by the repository's key
    assert oct(state.public_keys.stat().st_mode & 0o777) == "0o644"
    assert repokeys.certified_by(state.keyring, state.key, person)


def test_packages_need_a_signer(system: build.SystemRepo, person: str, homes: Path, tmp_path: Path) -> None:
    assert repos.run_init("") == 0
    state = RepoState.load("aur")
    built = tmp_path / "built"
    built.mkdir()
    # Signed by the person, a signer: added, and the database signed by the repository's key
    good = package_file(built, "good", "1-1")
    system.add([good], signing=True)
    assert "good" in repodb.Database.load(system.db).packages
    assert repokeys.signer_of(state.keyring, system.db) == state.key
    # Signed by someone else: refused, and its copies taken out of the repository's folder again
    stranger = repokeys.generate(homes / "stranger", "Mallory <mallory@example.org>")
    bad = package_file(built, "bad", "1-1")
    repokeys.sign(homes / "stranger", stranger, bad)
    with pytest.raises(build.BuildError, match="isn't signed by a signer"):
        commit.commit(commit.Change("aur", add=[bad]), system)
    assert not (system.root / bad.name).exists()
    assert "bad" not in repodb.Database.load(system.db).packages


def test_signers_add_remove_export(
    system: build.SystemRepo, person: str, homes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert repos.run_init("") == 0
    other = repokeys.generate(homes / "person", "Bob <bob@example.org>")
    assert repos.run_signers("add", [other]) == 0
    state = RepoState.load("aur")
    assert state.signers == [person, other]
    assert repokeys.certified_by(state.keyring, state.key, other)
    exported = tmp_path / "aur.asc"
    assert repos.run_signers("export", [str(exported)]) == 0
    client = homes / "client"
    assert sorted(repokeys.import_key(client, exported.read_text())) == sorted([state.key, person, other])
    # What a served repository gives its clients goes with its signers
    served = system.root / "aur.asc"
    assert repos.run_publish("https://repo.example.org/aur", None, None, False) == 0
    assert other in repokeys.read_keys(served.read_text())
    assert repos.run_signers("remove", [other]) == 0
    assert sorted(repokeys.read_keys(served.read_text())) == sorted([state.key, person])
    assert RepoState.load("aur").signers == [person]
    capsys.readouterr()
    assert repos.run_signers("list", []) == 0
    out = capsys.readouterr().out
    assert f"key {state.key} aur repository (pkgkiln) on " in out
    assert out.splitlines()[1] == f"signer {person} Alice <alice@example.org>"
    assert repos.run_signers("list", [], verbose=True) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "signer Alice <alice@example.org>" in lines and f"  fingerprint  {person}" in lines
    assert "  expires      never" in lines and "  algorithm    ed25519" in lines


def test_keys_that_expire(homes: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = homes / "expiring"
    repokeys.ensure(home)
    for name, when in (("Soon", "20d"), ("Later", "2y")):
        made = repokeys.gpg(
            home, "--passphrase", "", "--quick-gen-key", f"{name}: x <x@example.org>", "ed25519", "sign", when
        )
        assert made.returncode == 0
    listing = repokeys.gpg(home, "--armor", "--export").stdout
    keys = {key.names[0]: key for key in repokeys.read_keys(listing).values()}
    soon, later = keys["Soon: x <x@example.org>"], keys["Later: x <x@example.org>"]
    for key in (soon, later):
        repos.print_key("signer", key.fingerprint, key, verbose=False)
    first, second = capsys.readouterr().out.splitlines()
    assert first.endswith(f"Soon: x <x@example.org> (expires {repokeys.day(soon.expires)})")
    assert second.endswith("Later: x <x@example.org>")
    soon.expires = soon.created
    assert soon.expiry.startswith("expired ")


def test_export_without_a_key(system: build.SystemRepo, capsys: pytest.CaptureFixture[str]) -> None:
    assert repos.run_signers("export", []) == 1
    assert "repo init" in capsys.readouterr().err


def test_fingerprint_of_the_person(person: str) -> None:
    assert signing.fingerprint() == person
    assert signing.fingerprint("alice@example.org") == person
    assert signing.fingerprint("nobody@example.org") == ""


def test_migrate(
    system: build.SystemRepo, person: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pkgkiln import repostate
    from pkgkiln import system as system_side

    root_state = tmp_path / "var-lib-pkgkiln-repos"
    root_state.mkdir()
    for module in (commit, repostate, system_side):
        monkeypatch.setattr(module, "SYSTEM_STATE", root_state)
    owners = tmp_path / "owner-state"
    owners.mkdir()
    (owners / "state.json").write_text('{"explicit": ["old"]}\n')
    (owners / "state.json").chmod(0o600)
    change = commit.Change(
        "aur",
        migrate=str(owners),
        create_key="aur repository (pkgkiln)",
        signers_add={person: signing.public_key(person)},
    )
    commit.apply(change, system)
    state = RepoState.load("aur")
    # The state is the system's now, readable by everyone, with what it had
    assert state.path == root_state / "aur" / "state.json"
    assert oct(state.path.stat().st_mode & 0o777) == "0o644"
    assert state.explicit == {"old"} and state.signers == [person] and state.key
    # The repository's key signs its database from now on
    assert repokeys.signer_of(state.keyring, system.db) == state.key
    with pytest.raises(build.BuildError, match="belongs to root already"):
        commit.apply(commit.Change("aur", migrate=str(owners)), system)
    subprocess.run(["gpgconf", "--homedir", str(state.keyring), "--kill", "gpg-agent"], check=False)


def test_root_trusts_its_keys(system: build.SystemRepo, person: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Applied as root, the change that creates the key adds it to the host's pacman keyring, with the
    signers, so pacman takes the database it signs from now on."""
    trusted: list[list[str]] = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(commit, "trust_locally", lambda armoured, keys: trusted.append(keys))
    assert repos.run_init("") == 0
    state = RepoState.load("aur")
    assert trusted == [[state.key, person]]


def test_resign(
    system: build.SystemRepo,
    person: str,
    homes: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The packages someone else signed get the person's signature, the files as they are."""
    # The one the repository had, signed by its owner before (an aurutils user)
    owner = repokeys.generate(homes / "owner", "aurutils <aurutils@example.org>")
    (package,) = system.root.glob("old-*.pkg.tar.zst")
    repokeys.sign(homes / "owner", owner, package)
    content = package.read_bytes()
    assert repos.run_resign(dry_run=False) == 1
    assert "isn't a signer" in capsys.readouterr().err
    assert repos.run_init("") == 0
    armoured = repokeys.export(homes / "owner", [owner])
    commit.commit(commit.Change("aur", signers_add={owner: armoured}), system)
    state = RepoState.load("aur")
    assert repos.run_resign(dry_run=True) == 0
    assert repokeys.signer_of(state.keyring, package) == owner
    # An installed pkgkiln older than repo resign applies the change without the signatures
    with monkeypatch.context() as patch:
        patch.setattr(commit, "commit", lambda change, system: commit.Result())
        assert repos.run_resign(dry_run=False) == 1
    output = capsys.readouterr()
    assert "1 of 1 signatures weren't replaced" in output.err
    assert "repo signers remove" not in output.out
    assert repos.run_resign(dry_run=False) == 0
    assert repokeys.signer_of(state.keyring, package) == person
    assert package.read_bytes() == content
    assert f"repo signers remove {owner}" in capsys.readouterr().out
    assert not list(system.root.glob(".tmp.*"))
    # Nothing left to sign
    assert repos.run_resign(dry_run=False) == 0
    assert "0 of 1 packages to sign" in capsys.readouterr().err

    # Root's side checks for itself: a stranger's signature, and a file that isn't the listed one
    good = Path(f"{package}.sig").read_bytes()
    stranger = repokeys.generate(homes / "stranger", "Mallory <mallory@example.org>")
    copy = homes.parent / package.name
    copy.write_bytes(content)
    repokeys.sign(homes / "stranger", stranger, copy)
    theirs = base64.b64encode(Path(f"{copy}.sig").read_bytes()).decode()
    with pytest.raises(build.BuildError, match="isn't signed by a signer"):
        commit.commit(commit.Change("aur", signatures={package.name: theirs}), system)
    package.write_bytes(b"another file")
    with pytest.raises(build.BuildError, match="isn't the file the database"):
        commit.commit(commit.Change("aur", signatures={package.name: theirs}), system)
    with pytest.raises(build.BuildError, match="isn't a package of"):
        commit.commit(commit.Change("aur", signatures={"../x-1-1-any.pkg.tar.zst": theirs}), system)
    assert Path(f"{package}.sig").read_bytes() == good
    # The person's side doesn't sign it either
    Path(f"{package}.sig").unlink()
    assert repos.run_resign(dry_run=False) == 1
    assert "Not the files the database lists" in capsys.readouterr().err


CONF = "[options]\nColour\n\n# Arch's own\n[core]\nInclude = /etc/pacman.d/mirrorlist\n"


@pytest.fixture
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A system without a local repository, whose changes are applied in-process as root's; the
    folder of the states."""
    from pkgkiln import repostate
    from pkgkiln import system as system_side

    states = Path(tempfile.mkdtemp(prefix="pkgkiln-"))  # short, as above
    for module in (commit, repostate, system_side):
        monkeypatch.setattr(module, "SYSTEM_STATE", states)
    conf = tmp_path / "pacman.conf"
    conf.write_text(CONF)
    monkeypatch.setattr(pacmanconf, "PACMAN_CONF", conf)
    monkeypatch.setattr(pacmanconf, "INCLUDES", tmp_path)
    monkeypatch.setattr(repos, "local_repositories", dict)
    monkeypatch.setattr(commit, "commit", commit.apply)
    yield states
    for keyring in states.glob("*/keyring"):
        subprocess.run(["gpgconf", "--homedir", str(keyring), "--kill", "gpg-agent"], check=False)
    shutil.rmtree(states)


def test_init_creates_the_repository(empty: Path, person: str, tmp_path: Path) -> None:
    folder = tmp_path / "srv" / "packages"
    assert repos.run_init("", "mine", str(folder)) == 0
    state = RepoState.load("mine")
    assert state.path == empty / "mine" / "state.json" and state.signers == [person]
    # An empty database, signed by the key it got
    database = folder / "mine.db.tar.zst"
    assert repodb.Database.load(database).packages == {} and (folder / "mine.db").is_symlink()
    assert repokeys.signer_of(state.keyring, database) == state.key
    # First, above the comment of what was first
    include = tmp_path / "pkgkiln-mine.conf"
    assert include.read_text() == f"[mine]\nSigLevel = Required TrustedOnly\nServer = file://{folder}\n"
    line = f"Include = {include}\n\n"
    assert pacmanconf.PACMAN_CONF.read_text() == CONF.replace("# Arch's own", f"{line}# Arch's own")
    # It takes packages
    package = package_file(tmp_path, "tool", "1-1")
    repokeys.sign(Path(os.environ["GNUPGHOME"]), person, package)
    system = commit.new_repository("mine", folder)
    assert commit.apply(commit.Change("mine", add=[package]), system).added == ["tool"]


def test_init_creates_all_or_nothing(
    empty: Path,
    person: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "srv" / "packages"

    def nothing_left() -> None:
        assert not folder.parent.exists() and not list(empty.iterdir())

    for name, why in (("a b", "isn't a name"), ("core", "has a section")):
        assert repos.run_init("", name, str(folder)) == 1
        assert why in capsys.readouterr().err
        nothing_left()
    with monkeypatch.context() as patch:

        def fails(*_: object) -> None:
            raise RuntimeError("no entropy")

        patch.setattr(repokeys, "generate", fails)
        assert repos.run_init("", "mine", str(folder)) == 1
    nothing_left()
    assert pacmanconf.PACMAN_CONF.read_text() == CONF
    # A file that is there stays as it is
    include = tmp_path / "pkgkiln-mine.conf"
    assert not include.exists()
    include.write_text("someone's")
    assert repos.run_init("", "mine", str(folder)) == 1
    nothing_left()
    assert include.read_text() == "someone's"
    # One that is there isn't created again, or moved
    monkeypatch.setattr(repos, "local_repositories", lambda: {"mine": folder})
    assert repos.run_init("", "", str(folder)) == 1
    assert "repo migrate --folder" in capsys.readouterr().err


def test_a_renewed_key_reaches_the_clients(empty: Path, person: str, tmp_path: Path) -> None:
    """A signer's key added again with a later expiry updates the published file, and a client that
    trusted it only has to add it again."""
    folder, client = tmp_path / "srv", tmp_path / "client"
    own = Path(os.environ["GNUPGHOME"])
    assert repos.run_init("", "mine", str(folder)) == 0
    system = commit.new_repository("mine", folder)
    commit.apply(commit.Change("mine", publish={"url": "https://example.org/mine", "grace": 24}), system)
    published = folder / "mine.asc"
    try:
        repokeys.generate(client, "client@example.org")
        repokeys.import_key(client, published.read_text())
        assert not repokeys.gpg(own, "--quick-set-expire", person, "2y").returncode
        renewed = {person: repokeys.export(own, [person])}
        commit.apply(commit.Change("mine", signers_add=renewed), system)
        assert repokeys.read_keys(published.read_text())[person].expires > time.time() + 700 * 86400
        repokeys.import_key(client, published.read_text())
        exported = repokeys.read_keys(repokeys.export(client, [person]))
        assert exported[person].expires == repokeys.read_keys(renewed[person])[person].expires
    finally:
        subprocess.run(["gpgconf", "--homedir", str(client), "--kill", "gpg-agent"], check=False)
