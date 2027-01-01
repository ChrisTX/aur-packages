"""The build order, the multilib containers and the configurations of the builds."""

import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import build, chroot
from pkgkiln import system as system_side
from pkgkiln.plugins import dotnet
from pkgkiln.repo import Checkout, SelectionError

SRCINFO = {
    # dotnet-build-deps-10.0 is both a package and provided by the -bin selector: the package wins
    "selector": "pkgbase = selector\n\tpkgver = 1\n\tpkgrel = 1\n\narch = any\npkgname = dotnet-build-deps-10.0\n",
    "selector-bin": (
        "pkgbase = selector-bin\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n\n"
        "pkgname = selector-bin\n\tprovides = dotnet-build-deps-10.0=1\n"
    ),
    "lib": "pkgbase = lib\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = x86_64\n\tdepends = lib32-glibc\n\npkgname = lib\n",
    "app": (
        "pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = x86_64\n\tarch = aarch64\n"
        "\tmakedepends = dotnet-build-deps-10.0>=1\n\tdepends_x86_64 = lib\n\tdepends = glibc\n\n"
        "pkgname = app\n\npkgname = app-docs\n"
    ),
    "lone": "pkgbase = lone\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n\npkgname = lone\n",
}


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    for folder, srcinfo in SRCINFO.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(srcinfo)
    return Checkout(tmp_path, tmp_path)


def test_edges(checkout: Checkout) -> None:
    assert build.edges(checkout, {}) == {("selector", "app"), ("lib", "app")}
    # --dotnet-bin redirects the name to the -bin selector
    assert build.edges(checkout, {"dotnet-build-deps-10.0": "selector-bin"}) == {
        ("selector-bin", "app"),
        ("lib", "app"),
    }


def test_edges_prefer_the_source_built_provider(tmp_path: Path) -> None:
    """Of two packages that provide a name, the one built from source wins over the -bin one, in
    either order of their folders: dotnet-build-deps-11.0 is Arch Linux's current .NET's then."""
    srcinfo = {
        "a-11.0-bin": "pkgbase = a-11.0-bin\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = a-11.0-bin\n\tprovides = sel-11.0=1\n",
        "b": "pkgbase = b\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = b\n\tprovides = sel-11.0=1\n",
        "c-11.0-bin": "pkgbase = c-11.0-bin\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = c-11.0-bin\n\tprovides = sel-11.0=1\n",
        "app": "pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tmakedepends = sel-11.0\n\npkgname = app\n",
    }
    for folder, text in srcinfo.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(text)
    checkout = Checkout(tmp_path, tmp_path)
    assert build.edges(checkout, {}) == {("b", "app")}
    assert build.edges(checkout, {"sel-11.0": "c-11.0-bin"}) == {("c-11.0-bin", "app")}


def test_order(checkout: Checkout) -> None:
    graph = build.edges(checkout, {})
    order = build.order(checkout, ["app", "lone"], graph)
    assert order[-2:] == ["app", "lone"]
    assert sorted(order[:2]) == ["lib", "selector"]
    assert build.order(checkout, ["lib"], graph) == ["lib"]


def test_multilib_through_a_dependency(checkout: Checkout) -> None:
    graph = build.edges(checkout, {})
    assert build.multilib(checkout, "lib", graph)
    assert build.multilib(checkout, "app", graph)
    assert not build.multilib(checkout, "lone", graph)


def test_roots(checkout: Checkout) -> None:
    assert build.roots(checkout, ["app/", "lone"]) == ["app", "lone"]
    with pytest.raises(SelectionError, match="Not a group or package: nope"):
        build.roots(checkout, ["nope"])


def test_architectures(checkout: Checkout) -> None:
    assert build.architectures(checkout.root / "app") == ["x86_64", "aarch64"]


def test_cross_ready(checkout: Checkout) -> None:
    app = checkout.root / "app"
    # Not for aarch64 (x86_64 only, any): nothing to cross-build
    assert build.cross_ready(checkout.root / "lib")
    assert build.cross_ready(checkout.root / "lone")
    # For aarch64, building nothing (prebuilt sources, a selector)
    assert build.cross_ready(app)
    # Compiling, but not for $CARCH: the compilers would build for x86_64
    (app / "PKGBUILD").write_text("build() {\n  go build\n}\n")
    assert not build.cross_ready(app)
    for ready in (
        'build() {\n  case "$CARCH" in aarch64) rid=arm64 ;; esac\n}\n',
        'build() {\n  cc --sysroot="${ROOTFS_DIR}" x.c\n}\n',
        "source_aarch64=(x-arm64.tar.gz)\nbuild() {\n  make\n}\n",
    ):
        (app / "PKGBUILD").write_text(ready)
        assert build.cross_ready(app)


def test_cross_built(tmp_path: Path) -> None:
    def elf(machine: int) -> bytes:
        # Little endian (EI_DATA 1), e_machine at offset 18
        return b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little") + bytes(44)

    package = tmp_path / "x-1-1-aarch64.pkg.tar.gz"
    with tarfile.open(package, "w:gz") as archive:
        for name, content in [
            ("usr/bin/good", elf(183)),
            ("usr/bin/wrong", elf(62)),
            ("usr/share/doc/x/README", b"text, not an ELF file at all"),
        ]:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    assert build.cross_built(package) == ["usr/bin/wrong (x86_64)"]


def test_sanitise_makepkg_conf(tmp_path: Path) -> None:
    conf = tmp_path / "makepkg.conf"
    conf.write_text("CFLAGS=-O2\n")
    text = build.sanitise_makepkg_conf(conf, "address,undefined")
    assert text.startswith("CFLAGS=-O2\n")
    flags = f"-fsanitize=address,{build.UNDEFINED_CHECKS} -fno-omit-frame-pointer"
    assert f'CFLAGS+=" {flags}"' in text
    assert "function" not in text
    assert 'CFLAGS+=" -fsanitize=address -fno-omit-frame-pointer"' in build.sanitise_makepkg_conf(
        conf, "address"
    )


def test_alarm_pacman_conf_with_the_private_repository() -> None:
    text = build.alarm_pacman_conf(Path("/alarm"), ("aur-build", Path("/repo")))
    assert "CacheDir = /alarm/pkgcache\n" in text
    # The private repository comes before Arch Linux ARM's
    assert text.index("[aur-build]\nSigLevel = Never\nServer = file:///repo\n") < text.index("[core]")


def test_builds_for_and_needs_dotnet(checkout: Checkout) -> None:
    assert build.builds_for(checkout.root / "app", "aarch64")
    assert not build.builds_for(checkout.root / "app", "i686")
    # any builds for every architecture
    assert build.builds_for(checkout.root / "lone", "i686")
    # app makedepends on a dotnet-build-deps selector, lib doesn't depend on .NET
    assert dotnet.needs_dotnet(checkout.root / "app")
    assert not dotnet.needs_dotnet(checkout.root / "lib")


def test_archlinux32_pacman_conf() -> None:
    text = build.archlinux32_pacman_conf(Path("/a32"), ("aur-build", Path("/repo")))
    assert "Architecture = i686\n" in text
    assert "GPGDir" not in text
    assert text.index("[aur-build]\nSigLevel = Never\nServer = file:///repo\n") < text.index("[core]")
    assert "Server = https://mirror.archlinux32.org/$arch/$repo\n" in text
    assert "GPGDir = /a32/gnupg\n" in build.archlinux32_pacman_conf(Path("/a32"), gpgdir=Path("/a32/gnupg"))


def test_alarm_makepkg_conf(tmp_path: Path) -> None:
    root_conf = tmp_path / "root" / "etc" / "makepkg.conf"
    root_conf.parent.mkdir(parents=True)
    root_conf.write_text('CARCH="aarch64"\n')
    text = build.alarm_makepkg_conf(tmp_path)
    # CARCH exported, so arch-nspawn doesn't run setarch aarch64
    assert text.startswith('export CARCH="aarch64"\n')
    assert text.count("\nMAKEFLAGS=") == 1
    # arch-nspawn copied it into the root for the last build: the lines aren't added again
    root_conf.write_text(text)
    assert build.alarm_makepkg_conf(tmp_path) == text
    # Nor those of builds from before the rename of ./aur, whose comment ended differently
    old = "\n# Native aarch64 build under QEMU (./aur build --target aarch64-native)\nMAKEFLAGS=-j2\n"
    root_conf.write_text('export CARCH="aarch64"\n' + old * 2 + text.partition("\n")[2])
    assert build.alarm_makepkg_conf(tmp_path) == text


def test_archlinux32_makepkg_conf() -> None:
    text = build.archlinux32_makepkg_conf('CARCH="i686"\n')
    # CARCH stays a plain assignment, which arch-nspawn reads to run the build under setarch i686
    assert text.startswith('CARCH="i686"\n')
    assert "\nMAKEFLAGS=" in text
    # The root's copy from the last build has the lines already: they're not added twice
    assert build.archlinux32_makepkg_conf(text) == text


def test_repo_filename(tmp_path: Path) -> None:
    database = tmp_path / "core.db"
    with tarfile.open(database, "w:gz") as archive:
        for folder, filename in [
            ("archlinux32-keyring-transition-20220209-1.0", "transition.pkg.tar.zst"),
            ("archlinux32-keyring-20261017-1.0", "archlinux32-keyring-20261017-1.0-any.pkg.tar.zst"),
        ]:
            content = f"%FILENAME%\n{filename}\n\n%NAME%\n".encode()
            member = tarfile.TarInfo(f"{folder}/desc")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    assert (
        build.repo_filename(database, "archlinux32-keyring")
        == "archlinux32-keyring-20261017-1.0-any.pkg.tar.zst"
    )
    with pytest.raises(build.BuildError, match="pacman isn't in"):
        build.repo_filename(database, "pacman")


def package(folder: Path, version: str) -> Path:
    """A package file with nothing but its .PKGINFO, enough for repo-add."""
    path = folder / f"libx-{version}-x86_64.pkg.tar.gz"
    content = f"pkgname = libx\npkgbase = libx\npkgver = {version}\narch = x86_64\n".encode()
    with tarfile.open(path, "w:gz") as archive:
        member = tarfile.TarInfo(".PKGINFO")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return path


@pytest.mark.parametrize("remove", [False, True])
def test_system_repo_add(tmp_path: Path, remove: bool) -> None:
    built, root = tmp_path / "built", tmp_path / "repo"
    built.mkdir()
    root.mkdir()
    system = build.SystemRepo("custom", root, root / "custom.db.tar.gz")
    system.add([package(built, "1.0-1")], signing=False)
    # Ours above the AUR's at the same pkgver, which pacman's vercmp takes for newer, unlike repoctl's
    system.add([package(built, "1.0-1.1")], signing=False, remove=remove)
    assert (root / "libx-1.0-1-x86_64.pkg.tar.gz").exists() != remove
    # Not back to the older version (--prevent-downgrade)
    system.add([package(built, "1.0-1")], signing=False, remove=remove)
    with tarfile.open(system.db) as database:
        assert [name for name in database.getnames() if "/" not in name] == ["libx-1.0-1.1"]


def test_system_repo_remove(tmp_path: Path) -> None:
    """Packages go from the database with their files and signatures; one it doesn't have is ignored."""
    built, root = tmp_path / "built", tmp_path / "repo"
    built.mkdir()
    root.mkdir()
    system = build.SystemRepo("custom", root, root / "custom.db.tar.gz")
    system.add([package(built, "1.0-1")], signing=False)
    file = root / "libx-1.0-1-x86_64.pkg.tar.gz"
    Path(f"{file}.sig").touch()
    assert system.remove(["libx", "nope"], signing=False) == ["libx"]
    assert not file.exists() and not Path(f"{file}.sig").exists()
    with tarfile.open(system.db) as database:
        assert database.getnames() == []


def test_system_repo_remove_unlisted(tmp_path: Path) -> None:
    """The files the database doesn't list go, older than it, with their signatures; the listed ones,
    and an unlisted one newer than the database (a package being added), stay."""
    built, root = tmp_path / "built", tmp_path / "repo"
    built.mkdir()
    root.mkdir()
    system = build.SystemRepo("custom", root, root / "custom.db.tar.gz")
    system.add([package(built, "1.0-1")], signing=False)
    system.add([package(built, "1.0-1.1")], signing=False)
    old = root / "libx-1.0-1-x86_64.pkg.tar.gz"
    Path(f"{old}.sig").touch()
    orphan = root / "libx-0.9-1-x86_64.pkg.tar.gz.sig"
    orphan.touch()
    other = root / "notes.txt"
    other.touch()
    database_time = system.db.stat().st_mtime
    for path in (old, Path(f"{old}.sig"), orphan, other):
        os.utime(path, (database_time - 60, database_time - 60))
    adding = shutil.copy(package(built, "1.1-1"), root)
    os.utime(adding, (database_time + 60, database_time + 60))
    removed = system.remove_unlisted()
    assert sorted(path.name for path in removed) == sorted([old.name, f"{old.name}.sig", orphan.name])
    assert (root / "libx-1.0-1.1-x86_64.pkg.tar.gz").exists()
    assert Path(adding).exists() and other.exists()
    assert not Path(f"{system.db}.lck").exists()


def test_system_repo_lock_waits_for_repo_add(tmp_path: Path) -> None:
    system = build.SystemRepo("custom", tmp_path, tmp_path / "custom.db.tar.gz")
    lock = Path(f"{system.db}.lck")
    lock.write_text("1\n")
    with pytest.raises(build.BuildError, match="is still there"), system.locked(wait=0, attempts=2):
        pass
    # repo-add's lock stays, it isn't ours
    assert lock.exists()


def test_validate_refuses() -> None:
    with pytest.raises(build.BuildError, match="need a chroot build"):
        build.validate(build.Build(method="local", testing=True))
    with pytest.raises(build.BuildError, match="Unknown target"):
        build.validate(build.Build(target="sparc"))
    with pytest.raises(build.BuildError, match="i686 builds in Arch Linux 32"):
        build.validate(build.Build(target="pentium4"))
    with pytest.raises(build.BuildError, match="are for the packages --add adds"):
        # local: CI has makepkg, but not devtools, which a chroot build requires first
        build.validate(build.Build(method="local", signing=True))
    with pytest.raises(build.BuildError, match="--remove is for the packages --add adds"):
        build.validate(build.Build(method="local", remove=True))


def test_package_files(tmp_path: Path) -> None:
    names = [
        "app-1.0-1-x86_64.pkg.tar.zst",
        "app-1.0-1-x86_64.pkg.tar.zst.sig",
        "app-debug-1.0-1-x86_64.pkg.tar.xz",
        "app-docs-2:1.0-1-any.pkg.tar",
        "dotnet-sdk-10.0-bin-10.0.0.sdk100-3-x86_64.pkg.tar.gz",
        "dotnet-sdk-bin-11.0.0.sdk100-1-x86_64.pkg.tar.lz4",
        "app-1.0-1-x86_64.pkg.tar.unknown",
    ]
    for name in names:
        (tmp_path / name).touch()
    assert [f.name for f in build.package_files(tmp_path, "app")] == ["app-1.0-1-x86_64.pkg.tar.zst"]
    assert [f.name for f in build.package_files(tmp_path, "dotnet-sdk-bin")] == [
        "dotnet-sdk-bin-11.0.0.sdk100-1-x86_64.pkg.tar.lz4"
    ]
    # Every package file, compressed or not, without signatures and unknown extensions
    assert len(build.package_files(tmp_path)) == 5


def test_install_as_root_with_aur_pacman_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # env stands in for sudo or run0: it runs the command with its own options
    monkeypatch.setenv("AUR_PACMAN_AUTH", "env PKGKILN_TEST=1")
    assert build.auth() == ["env", "PKGKILN_TEST=1"]
    build.install_as_root("[options]\n", tmp_path / "pacman.conf")
    assert (tmp_path / "pacman.conf").read_text() == "[options]\n"
    monkeypatch.setenv("AUR_PACMAN_AUTH", "")
    assert build.auth() == ["sudo"]


def test_misplaced(tmp_path: Path) -> None:
    def package(folder: str, name: str, version: str) -> None:
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "PKGBUILD").write_text("")
        pkgver, pkgrel = version.split("-")
        (tmp_path / folder / ".SRCINFO").write_text(
            f"pkgbase = {name}\n\tpkgver = {pkgver}\n\tpkgrel = {pkgrel}\n\tarch = x86_64\n\npkgname = {name}\n"
        )

    package("overrides/ahead", "ahead", "2.1.10-1.1")
    package("overrides/caught", "caught", "2.1.10-1.1")
    package("overrides/same", "same", "1-1")
    package("overrides/demoted", "demoted", "1-1.1")
    package("overrides/gone", "gone", "1-1.1")
    package("local/rework", "rework", "2-1")
    package("local/behind", "behind", "1-1")
    package("local/ours", "ours", "1-1")
    package("local/promoted", "promoted", "3-1")
    package("top", "top", "0.1-1")
    arch = {
        "ahead": ("2.1.10-1", "extra"),
        "caught": ("2.1.10-2", "extra"),
        "same": ("1-1", "core"),
        "promoted": ("3-1", "extra"),
    }
    asked = []

    def aur(names: list[str]) -> dict[str, dict[str, object]]:
        asked.extend(names)
        return {"rework": {"Version": "1-3"}, "behind": {"Version": "1.1-1"}, "demoted": {"Version": "1-1"}}

    found = build.misplaced(Checkout(tmp_path, tmp_path), lambda name: arch.get(name), aur)
    notes = {problem.split(" ", 1)[0].rstrip(":"): problem for problem in found}
    # Overrides Arch Linux has caught up with, or dropped (to the AUR, or entirely); local/ that the
    # AUR is ahead of, or that Arch Linux has now. Not the top level, nor local/ without the AUR's
    assert sorted(notes) == [
        "local/behind", "local/promoted", "overrides/caught", "overrides/demoted", "overrides/gone", "overrides/same",
    ]  # fmt: skip
    assert (
        "move it to local/" in notes["overrides/demoted"] and "the AUR has it" in notes["overrides/demoted"]
    )
    assert "nor does the AUR" in notes["overrides/gone"]
    assert "move it to overrides/" in notes["local/promoted"]
    assert "top" not in asked


@pytest.mark.parametrize(("line", "signs"), [("BUILDENV+=(sign)", True), ("BUILDENV+=(sign '!sign')", False)])
def test_makepkg_signs_as_makepkg_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, signs: bool
) -> None:
    # The user's makepkg.conf, after the system's: the last of sign and !sign wins
    (tmp_path / "pacman").mkdir()
    (tmp_path / "pacman" / "makepkg.conf").write_text(line + "\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert build.makepkg_signs() is signs


def test_refresh_databases(tmp_path: Path) -> None:
    """A kept repository's databases, the cross repository's included, are newer than any copy."""
    (tmp_path / "aarch64").mkdir()
    databases = [
        tmp_path / "aur-build.db.tar.gz",
        tmp_path / "aur-build.files.tar.gz",
        tmp_path / "aarch64" / "aur-build-aarch64.db.tar.gz",
    ]
    for database in databases:
        database.write_bytes(b"")
        os.utime(database, (0, 0))
    (tmp_path / "pacman.conf").write_text("")
    os.utime(tmp_path / "pacman.conf", (0, 0))
    build.refresh_databases(tmp_path)
    assert all(database.stat().st_mtime > 0 for database in databases)
    # only the databases
    assert (tmp_path / "pacman.conf").stat().st_mtime == 0


def test_run_build_reports_failed_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_: object) -> int:
        raise subprocess.CalledProcessError(3, ["pacman-conf", "--repo-list"], stderr="error: no config\n")

    monkeypatch.setattr(build, "build_all", failing)
    assert build.run_build(Checkout(tmp_path, tmp_path), ["ours"], build.Build()) == 3
    err = capsys.readouterr().err
    assert "pkgkiln: pacman-conf --repo-list failed with exit code 3" in err
    assert "error: no config" in err


def test_satisfies() -> None:
    assert build.satisfies("6.2.1-1", ">=6")
    assert not build.satisfies("5.2.3-1", ">=6")
    assert build.satisfies("11.0.1.sdk101-1", "=11.0.1.sdk101")
    assert not build.satisfies("11.0.1.sdk101-1", "=11.0.1.sdk101-2")
    assert build.satisfies("1:0.1.35rc3-1", ">=1:0.1.35rc3")
    assert build.satisfies("1:0.1.35rc3-1", "<1:0.1.36rc1")
    assert build.satisfies("2-1", "")


def test_held_back() -> None:
    from pkgkiln.unneeded import Entry

    entries = {
        e.name: e
        for e in (
            # A library and what its dependant needs, built; the dependant failed
            Entry("libfoo", "libfoo", "2-1", provides=["libfoo.so=2-64"], dependencies=["libbar"]),
            Entry("libfoo-debug", "libfoo", "2-1", desc="Detached debugging symbols for libfoo"),
            Entry("libbar", "libbar", "1-1"),
            Entry("libfoo-docs", "libfoo", "2-1"),
            # Built, and nothing unbuilt depends on it
            Entry("tool", "tool", "1-1", dependencies=["glibc"]),
            Entry("xeus6", "xeus6", "6.2.1-1", provides=["xeus=6.2.1"]),
        )
    }
    unbuilt = {"app": ["libfoo.so", "glibc"], "other": ["xeus>=6"]}
    assert build.held_back(entries, unbuilt) == {"libfoo", "libfoo-debug", "libfoo-docs", "libbar", "xeus6"}
    assert build.held_back(entries, {}) == set()


def test_dependants() -> None:
    # What --dependants adds to the targets: what depends on them, through others too, to run or to
    # build; not a -bin package whose package built from source is among them
    graph = {
        ("dotnet-markdig", "powershell"),
        ("dotnet-markdig", "powershell-lts"),
        ("powershell", "powershell-mmi"),
        ("powershell", "powershell-mmi-bin"),
        ("powershell", "vscode-powershell"),
        ("dotnet-build-deps", "dotnet-markdig"),
        ("dotnet-build-deps", "other"),
    }
    assert build.dependants(["dotnet-markdig"], graph) == [
        "powershell",
        "powershell-lts",
        "powershell-mmi",
        "vscode-powershell",
    ]
    assert build.dependants(["vscode-powershell"], graph) == []


def test_pkgbuild_kept(tmp_path: Path) -> None:
    # makepkg writes pkgver()'s version into the PKGBUILD; the build leaves it as it was, also when it fails
    pkgbuild = tmp_path / "PKGBUILD"
    pkgbuild.write_text("pkgver=1.r1.gaaaaaaa\npkgrel=4\n")
    with build.pkgbuild_kept(tmp_path):
        pkgbuild.write_text("pkgver=1.r9.gbbbbbbb\npkgrel=1\n")
    assert pkgbuild.read_text() == "pkgver=1.r1.gaaaaaaa\npkgrel=4\n"
    with pytest.raises(RuntimeError), build.pkgbuild_kept(tmp_path):
        pkgbuild.write_text("pkgver=1.r9.gbbbbbbb\npkgrel=1\n")
        raise RuntimeError("the build failed")
    assert pkgbuild.read_text() == "pkgver=1.r1.gaaaaaaa\npkgrel=4\n"


def test_build_as_build_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    monkeypatch.setattr(system_side, "running_as_build_user", lambda: False)
    calls: list[tuple[list[str], Any]] = []
    monkeypatch.setattr(system_side, "stoppable", lambda command, cwd=None: record(calls, (command, cwd), 0))
    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    settings = build.Build(add=True, fetch_keys=True)
    assert (
        build.build_as_build_user(
            repository, tmp_path / "registry", settings, planned=["a", "/var/lib/pkgkiln/aur/b"]
        )
        == 0
    )
    ((command, cwd),) = calls
    # The installed package's code, in the build user's clone of the registry, into the staging folder
    assert command == [
        "sudo", "-u", "pkgkiln", "--",
        "sh", "-c", system_side.IN_FOLDER, str(tmp_path / "registry"),
        "/usr/bin/pkgkiln", "build", "--stage", "-K", "--planned", "a", "--planned", "/var/lib/pkgkiln/aur/b",
    ]  # fmt: skip
    assert cwd == tmp_path / "registry"


def test_publish_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import commit
    from pkgkiln import system as system_side
    from tests.test_repodb import package_file

    monkeypatch.setattr(system_side, "STAGING", tmp_path / "staging")
    monkeypatch.setattr(system_side, "running_as_build_user", lambda: False)
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    staged = tmp_path / "staging" / "aur"
    staged.mkdir(parents=True)
    # Built twice while it waited, a VCS package: only the newer one is published
    package_file(staged, "new", "0.r9-1")
    package_file(staged, "new", "1-1")
    signed: list[str] = []
    changes: list[commit.Change] = []
    commands: list[list[str]] = []
    monkeypatch.setattr(
        commit, "sign_packages", lambda files: signed.extend(str(file.parent) for file in files)
    )
    monkeypatch.setattr(commit, "commit", lambda change, system: changes.append(change))
    real_run = subprocess.run

    def run(command: list[str], **kwargs: Any) -> Any:
        # The build user's commands only, not vercmp
        return commands.append(command) if command[0] == "sudo" else real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    assert build.publish_staged(repository, remove=True) == 0
    # Copies signed outside the build user's folder, committed, then the staging folder emptied as it
    assert signed and not signed[0].startswith(str(staged))
    (change,) = changes
    assert [path.name for path in change.add] == ["new-1-1-x86_64.pkg.tar.zst"] and change.remove_replaced
    assert commands == [
        [
            "sudo",
            "-u",
            "pkgkiln",
            "--",
            "sh",
            "-c",
            system_side.IN_FOLDER,
            "/var/lib/pkgkiln/home",
            "find",
            str(staged),
            "-mindepth",
            "1",
            "-delete",
        ],
        [
            "sudo",
            "-u",
            "pkgkiln",
            "--",
            "sh",
            "-c",
            system_side.IN_FOLDER,
            "/var/lib/pkgkiln/home",
            "rm",
            "-f",
            "--",
            str(tmp_path / "staging" / "aur.json"),
        ],
    ]


def test_run_build_hands_a_root_repository_to_the_build_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pkgkiln import system as system_side
    from pkgkiln.repo import Checkout

    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: repository))
    monkeypatch.setattr(system_side, "running_as_build_user", lambda: False)
    monkeypatch.setattr(system_side, "system_repository", lambda name: True)
    monkeypatch.setattr(system_side, "registry_clone", lambda name, remote: tmp_path / "clone")
    built: list[Any] = []
    monkeypatch.setattr(build, "build_as_build_user", lambda *args: record(built, args, 0))
    monkeypatch.setattr(build, "publish_staged", lambda system, remove: record(built, "published", 0))
    checkout = Checkout(tmp_path, tmp_path)
    assert build.run_build(checkout, ["app"], build.Build(add=True)) == 0
    assert built[0][1] == tmp_path / "clone" and built[0][3] == ["app"] and built[1] == "published"
    # A build that was stopped publishes nothing, one that carried on past a failure the rest
    monkeypatch.setattr(system_side, "STAGING", tmp_path / "staging")
    staged = tmp_path / "staging" / "aur"
    staged.mkdir(parents=True)
    built.clear()
    monkeypatch.setattr(build, "build_as_build_user", lambda *args: 1)
    assert build.run_build(checkout, ["app"], build.Build(add=True)) == 1
    assert built == []
    build.Outcome(failed=["app"]).save(staged)
    assert build.run_build(checkout, ["app"], build.Build(add=True)) == 1
    assert built == ["published"]
    # Ctrl-C publishes nothing either, whatever an earlier build left
    built.clear()

    def stopped(*args: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(build, "build_as_build_user", stopped)
    with pytest.raises(KeyboardInterrupt):
        build.run_build(checkout, ["app"], build.Build(add=True))
    assert built == []


def test_carry_on_past_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import keys
    from pkgkiln.repo import Checkout
    from tests.test_repodb import package_file

    def package(name: str, *needs: str) -> str:
        folder = tmp_path / "clones" / name
        folder.mkdir(parents=True)
        lines = [f"pkgbase = {name}", "\tpkgver = 1", "\tpkgrel = 1", "\tarch = x86_64"]
        lines += [f"\tmakedepends = {need}" for need in needs]
        (folder / ".SRCINFO").write_text("\n".join([*lines, f"pkgname = {name}", ""]))
        (folder / "PKGBUILD").write_text("")
        return str(folder)

    # lib is built for app, which fails; plugin needs app, extra plugin; tool needs none of them
    packages = [
        package("lib"),
        package("app", "lib>=1"),
        package("plugin", "app"),
        package("extra", "plugin"),
        package("tool"),
    ]
    tried: list[str] = []
    offline = stop = False

    def fake_build(self: Any, folder: Path, *_: Any, **__: Any) -> list[Path]:
        tried.append(folder.name)
        if stop:
            raise KeyboardInterrupt
        self.failed = offline
        if offline or folder.name == "app":
            raise subprocess.CalledProcessError(255, ["makechrootpkg"])
        output = tmp_path / "output" / folder.name
        output.mkdir(parents=True)
        return [package_file(output, folder.name, "1-1")]

    monkeypatch.setattr(chroot.Chroot, "build", fake_build)
    monkeypatch.setattr(build, "aur_only_deps", lambda *_: [])
    monkeypatch.setattr(build, "multilib", lambda *_: False)
    monkeypatch.setattr(build, "fetch_sources", lambda _: None)
    monkeypatch.setattr(keys, "keyring", lambda: tmp_path)
    monkeypatch.setattr(keys, "prepare", lambda *_: None)
    monkeypatch.setenv("AUR_MAKEPKG_GNUPGHOME", "")

    def run(name: str, settings: build.Build) -> tuple[int, Path]:
        repo = tmp_path / name
        repo.mkdir()
        build.empty_database(repo, build.REPO_NAME)
        shutil.rmtree(tmp_path / "output", ignore_errors=True)
        tried.clear()
        none = tmp_path / "none"
        status = build.build_packages(
            Checkout(tmp_path, tmp_path), settings, packages, set(), repo, none, None, none, none, none,
            none, "multilib.conf", False, False, none, "x86_64",
        )  # fmt: skip
        return status, repo

    status, repo = run("staged", build.Build(stage=True))
    assert status == 1 and tried == ["lib", "app", "tool"]
    outcome = build.Outcome.load(repo)
    # lib waits for app, as it could break the one still there
    assert outcome == build.Outcome(["app"], {"plugin": "app", "extra": "plugin"}, ["lib"])
    names = [path.name for path in build.without_held(build.package_files(repo), outcome)]
    assert names == ["tool-1-1-x86_64.pkg.tar.zst"]
    # Ctrl-C isn't a failure to carry on past
    stop = True
    with pytest.raises(KeyboardInterrupt):
        run("stopped", build.Build(stage=True))
    assert tried == ["lib"]
    stop = False
    # A build for its own sake stops there
    with pytest.raises(subprocess.CalledProcessError):
        run("private", build.Build())
    assert tried == ["lib", "app"]
    # So does one whose container can't be updated: every package would fail
    offline = True
    with pytest.raises(subprocess.CalledProcessError):
        run("offline", build.Build(stage=True))
    assert tried == ["lib"]


@pytest.mark.skipif(shutil.which("repo-remove") is None, reason="needs repo-remove (pacman)")
def test_publish_staged_keeps_what_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import commit
    from pkgkiln import system as system_side
    from tests.test_repodb import package_file

    monkeypatch.setattr(system_side, "STAGING", tmp_path / "staging")
    monkeypatch.setattr(system_side, "as_build_user", lambda command: command)
    staged = tmp_path / "staging" / "aur"
    staged.mkdir(parents=True)
    build.empty_database(staged, build.REPO_NAME)
    output = tmp_path / "output"
    output.mkdir()
    chroot.add(
        staged, build.REPO_NAME, [package_file(output, name, "1-1") for name in ("lib", "tool", "other")]
    )
    (staged / "pacman.conf").write_text("")
    build.Outcome(["app"], {}, ["lib"]).save(staged)
    changes: list[commit.Change] = []
    monkeypatch.setattr(commit, "sign_packages", lambda files: None)
    monkeypatch.setattr(commit, "commit", lambda change, system: changes.append(change))
    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    assert build.publish_staged(repository, remove=False) == 0
    assert sorted(path.name for path in changes[0].add) == [
        "other-1-1-x86_64.pkg.tar.zst",
        "tool-1-1-x86_64.pkg.tar.zst",
    ]
    # The next build continues there, with the package that waits, in the files and the database
    assert [path.name for path in build.package_files(staged)] == ["lib-1-1-x86_64.pkg.tar.zst"]
    assert build.repo_names(staged / f"{build.REPO_NAME}.db.tar.gz") == {"lib"}
    assert (staged / "pacman.conf").exists() and build.Outcome.load(staged) is None


def test_stage_refuses_add() -> None:
    from pkgkiln.repo import Checkout

    with pytest.raises(build.BuildError, match="--stage"):
        build.build_all(
            Checkout(Path("/nonexistent"), Path("/nonexistent")), ["x"], build.Build(stage=True, add=True)
        )


def record(found: list[Any], item: Any, result: Any) -> Any:
    """Note a call in a list, and answer it: for stand-ins written as lambdas."""
    found.append(item)
    return result


def test_groups_and_providers(tmp_path: Path) -> None:
    from pkgkiln.repo import Checkout

    srcinfo = {
        "shell": "pkgbase = shell\n\tpkgver = 2\n\tpkgrel = 1\n\tgroups = full\n\npkgname = shell\n",
        "shell-lts": "pkgbase = shell-lts\n\tpkgver = 1\n\tpkgrel = 1\n\tprovides = shell=1\n\npkgname = shell-lts\n",
        "module": "pkgbase = module\n\tpkgver = 1\n\tpkgrel = 1\n\tgroups = full\n\tdepends = shell\n\npkgname = module\n",
    }
    for name, text in srcinfo.items():
        folder = tmp_path / "packages" / "aur" / name
        folder.mkdir(parents=True)
        (folder / "PKGBUILD").write_text("")
        (folder / ".SRCINFO").write_text(text)
    checkout = Checkout(tmp_path, tmp_path)
    # The members of a group of the PKGBUILDs, in the packages' order (build orders them by their
    # dependencies)
    assert build.roots(checkout, ["full"]) == ["packages/aur/module", "packages/aur/shell"]
    # A member a package given provides is left out, and that package takes its name
    assert build.roots(checkout, ["full", "shell-lts"]) == ["packages/aur/module", "packages/aur/shell-lts"]
    alias = build.provider_aliases(checkout, ["packages/aur/shell-lts"], None)
    assert alias == {"shell": "packages/aur/shell-lts"}
    assert ("packages/aur/shell-lts", "packages/aur/module") in build.edges(checkout, alias)
    assert ("packages/aur/shell", "packages/aur/module") not in build.edges(checkout, alias)


def test_newest_builds() -> None:
    names = [
        "tool-git-0.r99.gabc-1-any.pkg.tar.zst",
        "tool-git-0.r100.gdef-1-any.pkg.tar.zst",
        "tool-1:1-2-x86_64.pkg.tar.zst",
        "tool-2-1-x86_64.pkg.tar.zst",
    ]
    found = build.newest_builds([Path(name) for name in names])
    assert [file.name for file in found] == [names[2], names[1]]


def test_builds_for_the_repository_follow_testing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The build user's (--stage) like --add's: it fell back to the stable chroot."""
    monkeypatch.setattr(build, "uses_testing", lambda: True)
    staged = build.Build(stage=True)
    build.validate(staged)
    assert staged.testing
    # A test build stays with stable
    private = build.Build()
    build.validate(private)
    assert not private.testing
    monkeypatch.setattr(build, "uses_testing", lambda: False)
    with pytest.raises(build.BuildError, match="which the system doesn't use"):
        build.validate(build.Build(stage=True, testing=True))


def test_the_repositories_come_before_the_systems_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild at the same version has the file name of the build before, which the system's cache
    may still have: pacman has to find the repositories' files first, and download to our own folder."""
    (tmp_path / "pacman.conf.d").mkdir()
    (tmp_path / "pacman.conf.d" / "extra.conf").write_text(
        "[options]\n#CacheDir    = /var/cache/pacman/pkg/\nHoldPkg = pacman\n\n[extra]\nServer = https://example.org\n"
    )
    monkeypatch.setattr(build, "DEVTOOLS", tmp_path)
    monkeypatch.setattr(system_side, "pacman_caches", lambda: [Path("/var/cache/pacman/pkg")])
    conf = build.devtools_pacman_conf("extra.conf", Path("/private"), ("ours", Path("/srv/ours")))
    assert [line for line in conf.splitlines() if "CacheDir" in line] == [
        "CacheDir = /var/cache/pkgkiln/pacman /private /srv/ours /var/cache/pacman/pkg"
    ]
    assert conf.index("CacheDir") < conf.index("HoldPkg") < conf.index("[aur-build]") < conf.index("[extra]")
    # A repository's folder that is the system's cache as well is there once
    conf = build.devtools_pacman_conf("extra.conf", Path("/private"), ("ours", Path("/var/cache/pacman/pkg")))
    assert "CacheDir = /var/cache/pkgkiln/pacman /private /var/cache/pacman/pkg\n" in conf
