"""The lookups of the pins: which one a package gets, and what they read from it."""

import re
import struct
from pathlib import Path

import pytest

from pkgkiln import pins
from pkgkiln.plugins import dotnet
from pkgkiln.repo import Checkout
from pkgkiln.srcinfo import Srcinfo

COMMIT = "5b0aa725beef33c9cf6a1b00659a010c3d9120d3"


def package(root: Path, name: str, pkgver: str, pkgbuild: str) -> None:
    (root / name).mkdir()
    (root / name / "PKGBUILD").write_text(f"pkgver={pkgver}\n{pkgbuild}")
    (root / name / ".SRCINFO").write_text(
        f"pkgbase = {name}\n\tpkgver = {pkgver}\n\tpkgrel = 1\n"
        f"\tsource = {name}.tar.gz::https://github.com/owner/{name}/archive/{COMMIT}.tar.gz\n\npkgname = {name}\n"
    )


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checkout:
    (tmp_path / "pins.toml").write_text(
        '[vmr]\nvmr = "runtime"\n\n[file]\nfile = { pin = "_sdk", url = "https://x/v{pkgver}", pattern = "a" }\n'
    )
    (tmp_path / "pkgkiln.toml").write_text('[plugins]\nenabled = ["dotnet"]\n')
    package(tmp_path, "described", "2.2.r84.g5b0aa72", f"_commit={COMMIT}\n")
    package(tmp_path, "nuget", "1.0.0", f"_nugetid=Some.Package\n_commit={COMMIT}\n")
    package(tmp_path, "vmr", "10.0.14", f'_commit="{COMMIT}"\n')
    package(tmp_path, "file", "1.2.3", f"_sdk={COMMIT}\n")
    package(tmp_path, "unpinned", "1.0", "")
    monkeypatch.setattr(pins, "described_commit", lambda srcinfo, version: f"described {version}")
    monkeypatch.setattr(dotnet, "nuget_commit", lambda package, pkgbuild, version: f"nuget {version}")
    monkeypatch.setattr(dotnet, "vmr_commit", lambda version, path: f"vmr {version} {path}")
    monkeypatch.setattr(pins, "file_value", lambda url, pattern: f"file {url}")
    monkeypatch.setattr(dotnet, "official_build_id", lambda package, pkgbuild, version: f"build {version}")
    monkeypatch.setattr(pins, "submodule_commit", lambda repository, commit, path: f"sub {commit} {path}")
    monkeypatch.setattr(pins, "assets_commit", lambda repository, commit, path: f"assets {commit} {path}")
    monkeypatch.setattr(dotnet, "vmr_global_json", lambda release, keys: f"global {release} {'/'.join(keys)}")
    return Checkout(tmp_path, tmp_path)


def test_resolve_pins_by_package(checkout: Checkout) -> None:
    assert pins.resolve_pins(checkout, "described") == [("_commit", "described 2.2.r84.g5b0aa72")]
    assert pins.resolve_pins(checkout, "nuget") == [("_commit", "nuget 1.0.0")]
    assert pins.resolve_pins(checkout, "vmr") == [("_commit", "vmr 10.0.14 runtime")]
    assert pins.resolve_pins(checkout, "file") == [("_sdk", "file https://x/v1.2.3")]
    assert pins.resolve_pins(checkout, "unpinned") == []


def test_without_the_dotnet_plugin(checkout: Checkout) -> None:
    # The NuGet and VMR lookups are the .NET plugin's: without it, neither happens
    (checkout.root / "pkgkiln.toml").unlink()
    assert pins.resolve_pins(checkout, "nuget") == []
    assert pins.resolve_pins(checkout, "vmr") == []
    assert pins.resolve_pins(checkout, "described") == [("_commit", "described 2.2.r84.g5b0aa72")]


def test_reading_the_pkgbuild(checkout: Checkout) -> None:
    pkgbuild = "_packages=(\n  'Microsoft.Identity.Client'\n  Other\n)\n_sdks=(a b\n  c)\n"
    assert pins.array_first(pkgbuild, "_packages") == "Microsoft.Identity.Client"
    assert pins.array(pkgbuild, "_sdks") == ["a", "b", "c"]
    assert pins.array_first(pkgbuild, "_missing") == ""
    srcinfo = Srcinfo.load(checkout.root / "described")
    assert pins.github_repository(srcinfo) == "owner/described"
    git = Srcinfo.parse("pkgbase = x\n\tsource = git+https://github.com/a/b.git#commit=abc\n")
    assert pins.github_repository(git) == "a/b"


def test_set_pin_changes_its_line_only(tmp_path: Path) -> None:
    pkgbuild = tmp_path / "PKGBUILD"
    pkgbuild.write_text("pkgver=20261108\npkgrel=3\n_commit_a=aaa\n_commit_b='bbb'\n_commit_c=ccc\n")
    pins.set_pin(pkgbuild, "_commit_b", "new")
    pins.set_pin(pkgbuild, "_commit_a", "x")
    assert pkgbuild.read_text() == "pkgver=20261108\npkgrel=3\n_commit_a=x\n_commit_b='new'\n_commit_c=ccc\n"
    pins.set_pin(pkgbuild, "pkgver", "20261115")
    assert pkgbuild.read_text().startswith("pkgver=20261115\npkgrel=1\n_commit_a=x\n")
    assert pins.pin_value(pkgbuild, "_commit_c") == "ccc"


def test_next_pkgrel() -> None:
    assert pins.next_pkgrel("3") == "1"
    # Above another package at the same pkgver (X.1): below that one's release of the new pkgver too
    assert pins.next_pkgrel("1.1") == "0.1"
    assert pins.next_pkgrel("0.1") == "0.1"


def test_set_version(tmp_path: Path) -> None:
    pkgbuild = tmp_path / "PKGBUILD"
    pkgbuild.write_text("pkgname=x\npkgver=1.2\n# why\npkgrel=1.1\n_tag=v1.2\n")
    assert pins.set_version(pkgbuild, "1.2", "1.3", "0.1") == ""
    assert pkgbuild.read_text() == "pkgname=x\npkgver=1.3\n# why\npkgrel=0.1\n_tag=v1.2\n"
    pkgbuild.write_text("_ver=1.2\npkgver=$_ver\npkgrel=1\n")
    assert "non-standard pkgver" in pins.set_version(pkgbuild, "1.2", "1.3", "1")
    pkgbuild.write_text("pkgver=1.2\npkgrel=1\npkgver() {\n  echo 1.2\n}\n")
    assert "pkgver() function" in pins.set_version(pkgbuild, "1.2", "1.3", "1")
    assert pkgbuild.read_text().startswith("pkgver=1.2\n")


def test_upgrade_moves_the_pins_to_the_new_version(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lookups read the version from .SRCINFO: upgrade regenerates it before them, else they'd look up
    the old version's pins and leave them (4.93.0-1 of dotnet-microsoft-identity-client)."""
    from pkgkiln import updates, upstream

    def refresh(path: Path) -> None:
        """makepkg --printsrcinfo, as far as the lookups read it: pkgver."""
        pkgver = pins.pin_value(path / "PKGBUILD", "pkgver")
        srcinfo = (path / ".SRCINFO").read_text()
        (path / ".SRCINFO").write_text(re.sub(r"(?m)^\tpkgver = .*$", f"\tpkgver = {pkgver}", srcinfo))

    monkeypatch.setattr(pins, "require", lambda command, tools: None)
    monkeypatch.setattr(pins, "refresh", refresh)
    monkeypatch.setattr(pins, "update_checksums", lambda path: None)
    monkeypatch.setattr(upstream, "run_upstream", lambda checkout, packages: 0)
    monkeypatch.setattr(updates, "checked_packages", lambda checkout, packages: ["nuget"])
    monkeypatch.setattr(
        updates,
        "versions",
        lambda checkout, packages: [
            {
                "pkgbase": "nuget",
                "status": "success",
                "out_of_date": True,
                "others": [],
                "upstream_version": "1.1.0",
            }
        ],
    )
    (checkout.root / "nuget" / "PKGBUILD").write_text(
        f"pkgver=1.0.0\npkgrel=2\n_nugetid=Some.Package\n_commit={COMMIT}\n_officialbuildid=20260101.1\n"
    )
    assert pins.run_upgrade(checkout, ["nuget"]) == 0
    pkgbuild = checkout.root / "nuget" / "PKGBUILD"
    assert pins.pin_value(pkgbuild, "pkgver") == "1.1.0"
    assert pins.pin_value(pkgbuild, "pkgrel") == "1"
    assert pins.pin_value(pkgbuild, "_commit") == "nuget 1.1.0"
    # The official build moves with the version (dotnet-roslyn 5.12.0-1 kept 5.9.0's)
    assert pins.pin_value(pkgbuild, "_officialbuildid") == "build 1.1.0"
    assert f"_commit {COMMIT[:12]} -> nuget 1.1.0" in capsys.readouterr().out


def test_secondary_pins_follow_the_commit(checkout: Checkout) -> None:
    """_officialbuildid wherever there's one, submodules and assets as pins.toml says, at the commit the
    primary pins resolve to rather than the one the PKGBUILD has."""
    with (checkout.root / "pins.toml").open("a") as toml:
        toml.write(
            '\n[secondary]\nsubmodules = { _subcommit = "ext/Sub" }\n'
            'assets = { pin = "_assetscommit", path = "sdk/assets.json" }\n'
        )
    package(
        checkout.root,
        "secondary",
        "2.0.0",
        f"_nugetid=Some.Package\n_commit={COMMIT}\n_officialbuildid=20260101.1\n_subcommit=a\n_assetscommit=b\n",
    )
    assert pins.resolve_pins(checkout, "secondary") == [
        ("_commit", "nuget 2.0.0"),
        ("_officialbuildid", "build 2.0.0"),
        ("_subcommit", "sub nuget 2.0.0 ext/Sub"),
        ("_assetscommit", "assets nuget 2.0.0 sdk/assets.json"),
    ]


def test_release_pins_follow_the_selector(checkout: Checkout) -> None:
    """A value of the VMR's global.json at the release of the selector's version, not the package's."""
    with (checkout.root / "pins.toml").open("a") as toml:
        toml.write(
            '\n[follower]\nvmr_global_json = { pin = "_arcadever", selector = "selector", '
            'keys = ["msbuild-sdks", "Arcade"] }\n'
        )
    package(checkout.root, "selector", "10.0.16.sdk116", "")
    package(checkout.root, "follower", "3.0.0", f"_nugetid=Some.Package\n_commit={COMMIT}\n_arcadever=1\n")
    assert pins.resolve_pins(checkout, "follower") == [
        ("_commit", "nuget 3.0.0"),
        ("_arcadever", "global 10.0.116 msbuild-sdks/Arcade"),
    ]


def test_vmr_release() -> None:
    assert dotnet.vmr_release("10.0.16.sdk116") == "10.0.116"
    assert dotnet.vmr_release("11.0.0.sdk100") == "11.0.100"
    assert dotnet.vmr_release("10.0.16") == ""


def test_official_build_id_from_a_file_version() -> None:
    # VS_FIXEDFILEINFO: signature, structure version, then the file version's high and low halves
    version = struct.pack("<IIII", 0xFEEF04BD, 0x10000, (1 << 16) | 6500, (26 << 16) | 55904)
    key = "VS_VERSION_INFO".encode("utf-16-le") + b"\0\0\0\0"
    assert dotnet.file_version(b"PE\0\0 resources " + key + version + b" more") == (1, 6500, 26, 55904)
    # The signature's bytes elsewhere, e.g. in code (Microsoft.CodeAnalysis.dll), don't count
    stray = struct.pack("<IIII", 0xFEEF04BD, 0, (32 << 16) | 778, 28416 << 16)
    assert dotnet.file_version(b"code " + stray + key + version) == (1, 6500, 26, 55904)
    assert dotnet.file_version(b"code " + stray) is None
    # Arcade: yy, and (mm * 50 + dd) * 100 + revision; older versions write the year as 126
    assert dotnet.arcade_build_id((1, 6500, 26, 55904)) == "20261109.4"
    assert dotnet.arcade_build_id((1, 1700, 26, 55411)) == "20261104.11"
    assert dotnet.arcade_build_id((4, 900, 126, 11103)) == "20260211.3"
    # Not a build id: a file version without Arcade's encoding
    assert dotnet.arcade_build_id((1, 0, 0, 0)) == ""
