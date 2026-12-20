"""The plugins, and the hooks of the .NET plugin in builds."""

from pathlib import Path

import pytest

from aur_packages import build, plugins
from aur_packages.plugins import dotnet
from aur_packages.repo import Checkout

SRCINFO = {
    "dotnet-build-deps-10.0": "pkgbase = dotnet-build-deps-10.0\n\tpkgver = 1\n\tpkgrel = 1\n\n"
    "pkgname = dotnet-build-deps-10.0\n",
    "dotnet-build-deps-10.0-bin": "pkgbase = dotnet-build-deps-10.0-bin\n\tpkgver = 1\n\tpkgrel = 1\n\n"
    "pkgname = dotnet-build-deps-10.0-bin\n",
    # Only a -bin selector, Arch Linux has no source-built .NET of it: not aliased
    "dotnet-build-deps-12.0-bin": "pkgbase = dotnet-build-deps-12.0-bin\n\tpkgver = 1\n\tpkgrel = 1\n\n"
    "pkgname = dotnet-build-deps-12.0-bin\n",
    "powershell-build-deps-bin": "pkgbase = powershell-build-deps-bin\n\tpkgver = 1\n\tpkgrel = 1\n\n"
    "pkgname = powershell-build-deps-bin\n\npkgname = powershell-editor-services-build-deps-bin\n",
    "app": "pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = x86_64\n\tarch = i686\n"
    "\tmakedepends = dotnet-build-deps-10.0\n\npkgname = app\n",
    "tool": "pkgbase = tool\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = x86_64\n\tarch = i686\n\npkgname = tool\n",
}


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    for folder, srcinfo in SRCINFO.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(srcinfo)
    (tmp_path / "pkgkiln.toml").write_text('[plugins]\nenabled = ["dotnet"]\n')
    return Checkout(tmp_path, tmp_path)


def test_loading(checkout: Checkout) -> None:
    assert [plugin.name for plugin in plugins.enabled(checkout)] == ["dotnet"]
    assert plugins.is_enabled(checkout, "dotnet")
    with pytest.raises(ValueError, match="no plugin nope"):
        plugins.load("nope")
    (checkout.root / "pkgkiln.toml").unlink()
    assert plugins.enabled(checkout) == []


def test_dotnet_bin_aliases_the_source_built_selectors(checkout: Checkout) -> None:
    settings = build.Build(dotnet_bin=True)
    dotnet.Plugin().prepare_build(checkout, settings)
    assert settings.alias == {"dotnet-build-deps-10.0": "dotnet-build-deps-10.0-bin"}
    assert settings.preinstall == ["dotnet-build-deps-10.0-bin"]


def test_nuget_bin_aliases_our_libraries(checkout: Checkout) -> None:
    settings = build.Build(nuget_bin=True)
    dotnet.Plugin().prepare_build(checkout, settings)
    assert settings.alias == {
        "powershell-build-deps": "powershell-build-deps-bin",
        "powershell-editor-services-build-deps": "powershell-build-deps-bin",
    }
    assert settings.preinstall == ["powershell-build-deps-bin", "powershell-editor-services-build-deps-bin"]


def test_targets(checkout: Checkout) -> None:
    # Arch Linux ARM has no .NET: Microsoft's
    settings = build.Build(target="aarch64-native")
    dotnet.Plugin().prepare_build(checkout, settings)
    assert settings.dotnet_bin
    # No .NET for i686 at all
    with pytest.raises(build.BuildError, match="no build for i686"):
        dotnet.Plugin().prepare_build(checkout, build.Build(target="i686", dotnet_bin=True))
    with pytest.raises(build.BuildError, match="can't build packages with .NET.*: app$"):
        dotnet.Plugin().check_build(checkout, build.Build(target="i686"), ["app", "tool"], "i686")
    dotnet.Plugin().check_build(checkout, build.Build(target="i686"), ["tool"], "i686")
    dotnet.Plugin().check_build(checkout, build.Build(), ["app"], "x86_64")


def test_dotnet_options_need_the_plugin(checkout: Checkout) -> None:
    (checkout.root / "pkgkiln.toml").unlink()
    with pytest.raises(build.BuildError, match="need the dotnet plugin"):
        build.build_all(checkout, ["tool"], build.Build(dotnet_bin=True, dry_run=True))
