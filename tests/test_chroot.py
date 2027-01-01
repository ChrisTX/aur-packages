"""Clean-chroot builds with devtools, without aur build."""

from pathlib import Path
from typing import Any

import pytest

from pkgkiln import chroot, repodb, system
from tests.test_repodb import package_file


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> chroot.Chroot:
    conf = tmp_path / "pacman.conf"
    cache = tmp_path / "cache"
    cache.mkdir()
    conf.write_text(
        f"[options]\nCacheDir = {cache}/\n\n[aur-build]\nSigLevel = Never\nServer = file://{tmp_path}/repo\n\n"
        f"[cached]\nServer = file://{cache}\n"
    )
    monkeypatch.delenv("AUR_PACMAN_AUTH", raising=False)
    return chroot.Chroot(tmp_path / "x86_64", conf, Path("/makepkg.conf"), binds=(Path("/alarm/root"),))


def test_commands(container: chroot.Chroot, tmp_path: Path) -> None:
    # The private repository bound read-only, not the CacheDir (arch-nspawn binds that)
    assert container.file_binds() == ["/alarm/root", f"{tmp_path}/repo"]
    create, root, update = container.prepare_commands()
    assert create == ["sudo", "install", "-d", "-m", "755", str(tmp_path / "x86_64")]
    assert root == [
        "sudo",
        "mkarchroot",
        "-C",
        str(container.pacman_conf),
        "-M",
        "/makepkg.conf",
        str(tmp_path / "x86_64" / "root"),
        "base-devel",
    ]
    # A folder that's there, as the package creates them, isn't created again: the build user may not
    (tmp_path / "x86_64").mkdir()
    assert [command[1] for command in container.prepare_commands()] == ["mkarchroot", "arch-nspawn"]
    # Without the lock an interrupted update left
    assert update[:2] == ["sudo", "arch-nspawn"]
    assert update[-3:] == ["sh", "-c", "rm -f /var/lib/pacman/db.lck && exec pacman -Syu --noconfirm"]
    assert f"--bind-ro={tmp_path}/repo" in update
    # A root that's there is only updated
    (tmp_path / "x86_64" / "root").mkdir(parents=True)
    assert [command[1] for command in container.prepare_commands()] == ["arch-nspawn"]
    # The folder pacman downloads to is created if it's missing
    (tmp_path / "cache").rmdir()
    assert container.prepare_commands()[0] == [*create[:5], str(tmp_path / "cache")]
    command = container.build_command(["/repo/sel-1-1-any.pkg.tar.zst"])
    assert command[:2] == ["sudo", f"--preserve-env={','.join(chroot.PASSED_ON)}"]
    assert command[2:] == [
        "makechrootpkg",
        "-r",
        str(tmp_path / "x86_64"),
        "-D/alarm/root",
        f"-D{tmp_path}/repo",
        "-c",
        "-u",
        "-I",
        "/repo/sel-1-1-any.pkg.tar.zst",
    ]


def test_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUR_PACMAN_AUTH", "run0 --background=")
    assert chroot.auth() == ["run0", "--background="]
    assert chroot.auth_with_environment()[2:4] == ["--setenv=SRCDEST", "--setenv=SRCPKGDEST"]
    monkeypatch.setenv("AUR_PACMAN_AUTH", "doas")
    assert chroot.auth_with_environment() == ["doas"]


def test_prepared_once(container: chroot.Chroot, monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[list[str]] = []

    def run(command: list[str], *_: Any) -> int:
        runs.append(command)
        return 0

    monkeypatch.setattr(system, "stoppable", run)
    (container.root).mkdir(parents=True)
    container.prepare()
    container.prepare()
    assert [command[1] for command in runs if command[0] == "sudo"] == ["arch-nspawn"]


def test_add(tmp_path: Path) -> None:
    repo, built = tmp_path / "repo", tmp_path / "built"
    repo.mkdir()
    built.mkdir()
    file = package_file(built, "tool", "1-1")
    [moved] = chroot.add(repo, "aur-build", [file])
    assert moved == repo / file.name and not built.exists()
    assert repodb.Database.load(repo / "aur-build.db.tar.gz").packages["tool"].version == "1-1"
