"""The .NET plugin: building with Arch Linux's source-built .NET or Microsoft's, and the pins .NET
packages have (docs/design/library.md).

- The selectors: dotnet-build-deps-<version> picks Arch Linux's source-built .NET with its
  artifacts, its -bin twin Microsoft's .NET and nuget.org; --dotnet-bin aliases the source-built
  selectors to the -bin ones in a build, --nuget-bin our libraries (powershell-build-deps) to their
  -bin package, and both preinstall them into each chroot. aarch64-native implies --dotnet-bin, as
  Arch Linux ARM has no .NET; i686 has no .NET at all.
- The pins: a _commit as the repository commit of the NuGet package of the version, or a commit of
  the VMR's (dotnet/dotnet) release; an _officialbuildid as the build Arcade encodes in the file
  version of the NuGet package's assembly; a value of the VMR's global.json at a selector's release.
"""

import io
import re
import struct
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pkgkiln import plugins
from pkgkiln.build import DEPENDS, Build, BuildError, bare, builds_for, srcinfo_lines
from pkgkiln.pins import array_first, pin_value
from pkgkiln.repo import Checkout, package_name
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.web import request, request_json


def needs_dotnet(package: Path) -> bool:
    """Whether a package builds or runs with .NET: it depends on a dotnet-* package (the SDK, a
    runtime, a dotnet-build-deps selector)."""
    return any(
        DEPENDS.match(key) and bare(value).startswith("dotnet-") for key, value in srcinfo_lines(package)
    )


def nuget_id(package: Path, pkgbuild: str) -> str:
    """The package's NuGet id: _nugetid, else the first of _packages, else the .nvchecker.toml's
    packageid."""
    nuget_id = pin_value(package / "PKGBUILD", "_nugetid") or array_first(pkgbuild, "_packages")
    nvchecker = package / ".nvchecker.toml"
    if (
        not nuget_id
        and nvchecker.exists()
        and (match := re.search(r"packageid:([^&\"]+)", nvchecker.read_text()))
    ):
        nuget_id = match[1]
    return nuget_id


def nupkg(nuget_id: str, version: str) -> bytes | None:
    """A NuGet package from nuget.org, None if it can't be fetched."""
    lower = nuget_id.lower()
    return request(f"https://api.nuget.org/v3-flatcontainer/{lower}/{version}/{lower}.{version}.nupkg")


def nuget_commit(package: Path, pkgbuild: str, version: str) -> str:
    """The upstream commit a version was published from, best effort: the repository commit of the
    NuGet package's nuspec, by the package's NuGet id (nuget_id)."""
    if not (nuget := nuget_id(package, pkgbuild)):
        return ""
    lower = nuget.lower()
    # The flat container serves the nuspec on its own; else from the whole package
    nuspec = request(f"https://api.nuget.org/v3-flatcontainer/{lower}/{version}/{lower}.nuspec")
    if nuspec is None and (package_bytes := nupkg(nuget, version)) is not None:
        try:
            with zipfile.ZipFile(io.BytesIO(package_bytes)) as archive:
                name = next((n for n in archive.namelist() if n.endswith(".nuspec")), None)
                nuspec = archive.read(name) if name else None
        except zipfile.BadZipFile:
            nuspec = None
    match = re.search(r'commit="([0-9a-f]{40})"', (nuspec or b"").decode(errors="replace"), re.IGNORECASE)
    return match[1] if match else ""


def file_version(assembly: bytes) -> tuple[int, int, int, int] | None:
    """The file version of a PE file, from the VS_FIXEDFILEINFO of its version resource: the key
    VS_VERSION_INFO (UTF-16), then, aligned, the signature 0xFEEF04BD, the structure's version and the
    file version. Only after the key, as the signature's bytes can occur anywhere in code or data."""
    key = "VS_VERSION_INFO".encode("utf-16-le")
    at = assembly.find(key)
    while at >= 0:
        signature = assembly.find(b"\xbd\x04\xef\xfe", at + len(key), at + len(key) + 8)
        if signature >= 0 and len(assembly) >= signature + 16:
            high, low = struct.unpack_from("<II", assembly, signature + 8)
            return high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF
        at = assembly.find(key, at + 1)
    return None


def arcade_build_id(version: tuple[int, int, int, int]) -> str:
    """The official build id (yyyymmdd.revision) that Arcade encodes in the last two parts of a file
    version: yy, and (mm * 50 + dd) * 100 + revision."""
    _, _, year, encoded = version
    # Some (older) Arcade versions write the year with a hundred added, 126 for 2026
    year %= 100
    date, revision = divmod(encoded, 100)
    month, day = divmod(date, 50)
    if not (1 <= month <= 12 and 1 <= day <= 31 and revision):
        return ""
    return f"20{year:02}{month:02}{day:02}.{revision}"


def official_build_id(package: Path, pkgbuild: str, version: str) -> str:
    """The official build a version was published from: the build id the file version of the NuGet
    package's assembly of the same name encodes."""
    if not (nuget := nuget_id(package, pkgbuild)) or (package_bytes := nupkg(nuget, version)) is None:
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(package_bytes)) as archive:
            name = next(
                (
                    n
                    for n in sorted(archive.namelist())
                    if re.fullmatch(rf"lib/[^/]+/{re.escape(nuget)}\.dll", n, re.IGNORECASE)
                ),
                None,
            )
            assembly = archive.read(name) if name else b""
    except zipfile.BadZipFile:
        return ""
    found = file_version(assembly)
    return arcade_build_id(found) if found else ""


def vmr_commit(version: str, path: str) -> str:
    """The commit of one of the repositories of .NET's VMR (dotnet/dotnet) a release was built from."""
    manifest = request_json(
        f"https://raw.githubusercontent.com/dotnet/dotnet/v{version}/src/source-manifest.json"
    )
    repositories = manifest.get("repositories", []) if isinstance(manifest, dict) else []
    return next((str(r.get("commitSha", "")) for r in repositories if r.get("path") == path), "")


def vmr_release(selector_version: str) -> str:
    """The VMR's release (its tag, without the v) of a selector's version: the SDK of 10.0.16.sdk116 is
    10.0.116, the major and minor version and the SDK's feature band and patch."""
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.[0-9]+\.sdk([0-9]+)", selector_version)
    return f"{match[1]}.{match[2]}.{match[3]}" if match else ""


def vmr_global_json(release: str, keys: list[str]) -> str:
    """A value of global.json of .NET's VMR (dotnet/dotnet) at a release's tag, by its keys."""
    value: object = request_json(f"https://raw.githubusercontent.com/dotnet/dotnet/v{release}/global.json")
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, str) else ""


class Plugin(plugins.Plugin):
    """The hooks of the .NET plugin."""

    name = "dotnet"

    # The .NET a package builds with, a feature band like 10.0
    chosen_versions = frozenset({"_dotnetsdkver", "_dotnetver"})

    def prepare_build(self, checkout: Checkout, build: Build) -> None:
        """The -bin selectors, aliased for the source-built ones, and preinstalled into each chroot
        (makechrootpkg -I) once built.

        So pacman doesn't resolve the names the packages depend on to Arch's .NET or the source-built
        selectors in another repository: a selector depends on Microsoft's packages by their own names,
        which aur sync built into the private repository, and those provide the names of Arch's.
        --dotnet-bin: one per .NET version with a source-built selector (not dotnet-build-deps-11.0-bin,
        the only provider of its .NET anyway); --nuget-bin: the packages of the split
        powershell-build-deps-bin.
        """
        if build.target == "aarch64-native" and not build.dotnet_bin:
            print(
                "Arch Linux ARM has no .NET, --target aarch64-native builds with Microsoft's (--dotnet-bin)",
                file=sys.stderr,
            )
            build.dotnet_bin = True
        if build.target == "i686" and (build.dotnet_bin or build.nuget_bin):
            raise BuildError("--dotnet-bin and --nuget-bin are for .NET, which has no build for i686")
        if build.dotnet_bin:
            for folder in checkout.package_dirs():
                selector = package_name(folder)
                if not re.fullmatch(r"dotnet-build-deps-.+-bin", selector):
                    continue
                if checkout.package_dir(selector.removesuffix("-bin")) is None:
                    continue
                build.alias[selector.removesuffix("-bin")] = folder
                build.preinstall.append(selector)
        if build.nuget_bin:
            split = checkout.package_dir("powershell-build-deps-bin")
            if split is None:
                raise BuildError("--nuget-bin needs powershell-build-deps-bin")
            names = list(Srcinfo.load(checkout.root / split).packages)
            for name in names:
                build.alias[name.removesuffix("-bin")] = split
            build.preinstall += list(names)

    def check_build(self, checkout: Checkout, build: Build, packages: Sequence[str], carch: str) -> None:
        """No .NET for i686: neither Arch Linux 32 nor Microsoft builds it for 32-bit x86."""
        if build.target != "i686":
            return
        dotnet = [
            p for p in packages if builds_for(checkout.root / p, carch) and needs_dotnet(checkout.root / p)
        ]
        if dotnet:
            raise BuildError(
                "--target i686 can't build packages with .NET, which neither Arch Linux 32 nor Microsoft "
                f"builds for 32-bit x86: {', '.join(dotnet)}"
            )

    def configured_pins(self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any]) -> plugins.Pins:
        """A _commit of the VMR's release of the version, as pins.toml's vmr says (a package not on
        NuGet, built from the VMR's sources)."""
        if "vmr" not in setting:
            return []
        return [("_commit", vmr_commit(srcinfo.first("pkgver"), setting["vmr"]))]

    def fallback_pins(self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any]) -> plugins.Pins:
        """The _commit of the NuGet package of the version, the repository commit of its nuspec;
        empty, which pins reports, without a NuGet id."""
        pkgbuild = (package / "PKGBUILD").read_text()
        return [("_commit", nuget_commit(package, pkgbuild, srcinfo.first("pkgver")))]

    def secondary_pins(
        self, package: Path, srcinfo: Srcinfo, setting: dict[str, Any], commit: str
    ) -> plugins.Pins:
        """_officialbuildid wherever a PKGBUILD has one: the build of the NuGet package's assembly."""
        if not pin_value(package / "PKGBUILD", "_officialbuildid"):
            return []
        pkgbuild = (package / "PKGBUILD").read_text()
        return [("_officialbuildid", official_build_id(package, pkgbuild, srcinfo.first("pkgver")))]

    def release_pins(self, checkout: Checkout, setting: dict[str, Any]) -> plugins.Pins:
        """A value of the VMR's global.json at the release of a .NET selector, as pins.toml's
        vmr_global_json says, e.g. the Arcade the VMR builds that .NET with. Stale when the selector
        is upgraded, which upgrade doesn't change in the packages that follow it."""
        if "vmr_global_json" not in setting:
            return []
        entry = setting["vmr_global_json"]
        folder = checkout.package_dir(entry["selector"])
        release = vmr_release(Srcinfo.load(checkout.root / folder).first("pkgver")) if folder else ""
        return [(entry["pin"], vmr_global_json(release, entry["keys"]) if release else "")]
