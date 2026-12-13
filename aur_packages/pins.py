"""The pins of the PKGBUILDs: commits and other values a version names, offline and online.

pins (offline, the hook) checks that a _commit is the commit a pkgver like git describe's names;
pins --online looks up what every pin should be, and --update rewrites the stale ones.
"""

import io
import re
import struct
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from aur_packages import upstream
from aur_packages.repo import Checkout
from aur_packages.srcinfo import Srcinfo
from aur_packages.tools import require
from aur_packages.web import request, request_json


def pin_value(pkgbuild: Path, name: str) -> str:
    """The value a PKGBUILD assigns to a variable on a line of its own, quoted or not."""
    pattern = re.compile(rf"^{re.escape(name)}=[\"']?([^\"']*)[\"']?$")
    for line in pkgbuild.read_text().splitlines():
        if match := pattern.match(line):
            return match[1]
    return ""


def set_pin(pkgbuild: Path, name: str, value: str) -> None:
    """Set a pinned variable in a PKGBUILD, on a line of its own like pin_value reads it, and pkgrel to 1
    with pkgver."""
    pattern = re.compile(rf"^({re.escape(name)}=[\"']?)[^\"']*([\"']?)$")
    lines = []
    for line in pkgbuild.read_text().splitlines(keepends=True):
        body = line.rstrip("\n")
        if pattern.match(body):
            body = pattern.sub(lambda match: f"{match[1]}{value}{match[2]}", body)
        elif name == "pkgver" and body.startswith("pkgrel="):
            body = "pkgrel=1"
        lines.append(body + line[len(line.rstrip("\n")) :])
    pkgbuild.write_text("".join(lines))


def short_pin(value: str) -> str:
    """Commits in full are shown as 12 characters."""
    return value[:12] if re.fullmatch(r"[0-9a-f]{40}", value) else value


def array_first(pkgbuild: str, name: str) -> str:
    """The first element of an array a PKGBUILD assigns, on one line or several."""
    if match := re.search(rf"^{re.escape(name)}=\(\s*([^\s)]+)", pkgbuild, re.MULTILINE):
        return match[1].strip("'\"")
    return ""


def array(pkgbuild: str, name: str) -> list[str]:
    """The elements of an array a PKGBUILD assigns, without expansions."""
    if match := re.search(rf"^{re.escape(name)}=\(([^)]*)\)", pkgbuild, re.MULTILINE):
        return [word.strip("'\"") for word in match[1].split()]
    return []


def github_repository(srcinfo: Srcinfo) -> str:
    """owner/repository of the first source on GitHub, a git checkout or an archive."""
    for source in srcinfo.base.get("source", []):
        if match := re.search(r"github\.com/([^/]+)/([^/#?]+?)(\.git)?([/#?]|$)", source):
            return f"{match[1]}/{match[2]}"
    return ""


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


def submodule_commit(repository: str, commit: str, path: str) -> str:
    """The commit of a git submodule at a commit of a repository on GitHub."""
    content = request_json(f"https://api.github.com/repos/{repository}/contents/{path}?ref={commit}")
    if isinstance(content, dict) and content.get("type") == "submodule":
        return str(content.get("sha", ""))
    return ""


def assets_commit(repository: str, commit: str, path: str) -> str:
    """The commit of the recordings an Azure SDK's assets.json names at a commit: its Tag, in the
    AssetsRepo (Azure/azure-sdk-assets)."""
    assets = request_json(f"https://raw.githubusercontent.com/{repository}/{commit}/{path}")
    if (
        not isinstance(assets, dict)
        or not (tag := assets.get("Tag"))
        or not (repo := assets.get("AssetsRepo"))
    ):
        return ""
    remote = subprocess.run(
        ["git", "ls-remote", f"https://github.com/{repo}.git", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
        capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    refs: dict[str, str] = {}
    for line in remote.splitlines():
        sha, ref = line.split("\t")
        refs[ref] = sha
    # An annotated tag's commit is its peeled ref (^{})
    return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}", "")


def described_commit(srcinfo: Srcinfo, version: str) -> str:
    """The full commit a pkgver like git describe's names (….r84.g5b0aa72), on GitHub."""
    match = re.search(r"\.g([0-9a-f]{7,40})$", version)
    repository = github_repository(srcinfo)
    if not match or not repository:
        return ""
    commit = request_json(f"https://api.github.com/repos/{repository}/commits/{match[1]}")
    return commit.get("sha", "") if isinstance(commit, dict) else ""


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


def file_value(url: str, pattern: str) -> str:
    """The first group of a pattern in a file, e.g. a commit in the CI workflow of a release."""
    body = request(url)
    match = re.search(pattern, (body or b"").decode(errors="replace"), re.MULTILINE)
    return match[1] if match else ""


def branch_pins(package: Path, srcinfo: Srcinfo, repository: str) -> list[tuple[str, str]]:
    """The head of each branch _commit_BRANCH pins (the branches of _sdks), and pkgver from the date of
    the newest commit, or with only older commits the next pkgrel."""
    pkgbuild = (package / "PKGBUILD").read_text()
    remote = subprocess.run(
        ["git", "ls-remote", "--heads", f"https://github.com/{repository}.git"],
        capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    heads = {
        ref.removeprefix("refs/heads/"): head
        for head, ref in (line.split("\t") for line in remote.splitlines())
    }
    version, pkgver, changed = srcinfo.first("pkgver"), srcinfo.first("pkgver"), False
    pins = []
    for branch in array(pkgbuild, "_sdks"):
        head = heads.get(branch, "")
        pins.append((f"_commit_{branch}", head))
        if not head or head == pin_value(package / "PKGBUILD", f"_commit_{branch}"):
            continue
        changed = True
        commit = request_json(f"https://api.github.com/repos/{repository}/commits/{head}")
        date = (
            str(commit.get("commit", {}).get("committer", {}).get("date", ""))
            if isinstance(commit, dict)
            else ""
        )
        date = date[:10].replace("-", "")
        if re.fullmatch(r"[0-9]{8}", date) and int(date) > int(version):
            version = date
    pins.append(("pkgver", version))
    if changed and version == pkgver:
        pins.append(("pkgrel", str(int(srcinfo.first("pkgrel")) + 1)))
    return pins


def settings(checkout: Checkout) -> dict[str, Any]:
    """pins.toml: the packages whose pins need more than the lookups by their pkgver."""
    return tomllib.loads((checkout.root / "pins.toml").read_text())


def resolve_pins(checkout: Checkout, name: str) -> list[tuple[str, str]]:
    """The values a package's pins should have, empty where they can't be determined; none without pins.

    As pins.toml says for the package, else the _commit a pkgver like git describe's names, else the
    commit of the NuGet package of the version; then the pins that follow from those (secondary_pins),
    and those that follow another package's version (release_pins).
    """
    package = checkout.root / name
    srcinfo = Srcinfo.load(package)
    setting = settings(checkout).get(package.name, {})
    pins = primary_pins(package, srcinfo, setting)
    commit = dict(pins).get("_commit", pin_value(package / "PKGBUILD", "_commit"))
    return pins + secondary_pins(package, srcinfo, setting, commit) + release_pins(checkout, setting)


def primary_pins(package: Path, srcinfo: Srcinfo, setting: dict[str, Any]) -> list[tuple[str, str]]:
    """The pins a version names: the commit it was published from, or as pins.toml says."""
    version = srcinfo.first("pkgver")
    if "branches" in setting:
        return branch_pins(package, srcinfo, setting["branches"])
    if "file" in setting:
        url = setting["file"]["url"].format(pkgver=version)
        return [(setting["file"]["pin"], file_value(url, setting["file"]["pattern"]))]
    if not re.fullmatch(r"[0-9a-f]{7,40}", pin_value(package / "PKGBUILD", "_commit")):
        return []
    if "vmr" in setting:
        return [("_commit", vmr_commit(version, setting["vmr"]))]
    if re.search(r"\.g[0-9a-f]{7,40}$", version):
        return [("_commit", described_commit(srcinfo, version))]
    return [("_commit", nuget_commit(package, (package / "PKGBUILD").read_text(), version))]


def secondary_pins(
    package: Path, srcinfo: Srcinfo, setting: dict[str, Any], commit: str
) -> list[tuple[str, str]]:
    """The pins that follow from the version and its commit: _officialbuildid wherever a PKGBUILD has
    one, the build of the NuGet package's assembly; and as pins.toml says, the commits of submodules
    (submodules) and of an Azure SDK's recordings (assets), at the commit, empty without one."""
    pkgbuild = (package / "PKGBUILD").read_text()
    pins = []
    if pin_value(package / "PKGBUILD", "_officialbuildid"):
        version = srcinfo.first("pkgver")
        pins.append(("_officialbuildid", official_build_id(package, pkgbuild, version)))
    repository = github_repository(srcinfo)
    for pin, path in setting.get("submodules", {}).items():
        pins.append((pin, submodule_commit(repository, commit, path) if commit else ""))
    if "assets" in setting:
        assets = setting["assets"]
        pins.append((assets["pin"], assets_commit(repository, commit, assets["path"]) if commit else ""))
    return pins


def release_pins(checkout: Checkout, setting: dict[str, Any]) -> list[tuple[str, str]]:
    """The pins that follow another package's version rather than the package's own, as pins.toml
    says: a value of the VMR's global.json at the release of a .NET selector (vmr_global_json), e.g.
    the Arcade the VMR builds that .NET with. Stale when the selector is upgraded, which upgrade
    doesn't change in the packages that follow it."""
    if "vmr_global_json" not in setting:
        return []
    entry = setting["vmr_global_json"]
    folder = checkout.package_dir(entry["selector"])
    release = vmr_release(Srcinfo.load(checkout.root / folder).first("pkgver")) if folder else ""
    return [(entry["pin"], vmr_global_json(release, entry["keys"]) if release else "")]


def update_checksums(package: Path) -> None:
    """updpkgsums on a package whose pins changed, without the .part files of interrupted downloads.

    makepkg resumes those with a range request, which GitHub's archives of a commit, made on the fly,
    don't support, so curl would fail on every later try until the file is gone.
    """
    for part in package.glob("*.part"):
        part.unlink()
    subprocess.run(["updpkgsums"], cwd=package, check=True)


def finish(name: str, package: Path, checksums: bool) -> bool:
    """updpkgsums (with checksums) and refresh after pins changed; whether they succeeded."""
    try:
        if checksums:
            update_checksums(package)
        refresh(package)
    except subprocess.CalledProcessError as error:
        print(
            f"{name}: {error.cmd[0]} failed: its pins are updated, but not its checksums or .SRCINFO",
            file=sys.stderr,
        )
        return False
    return True


def refresh(package: Path) -> None:
    """Format the PKGBUILD (updpkgsums aligns the checksums its own way) and regenerate .SRCINFO.

    Not an override's PKGBUILD, which keeps Arch Linux's style, updpkgsums' alignment included, so that
    Arch's updates merge cleanly; the style hooks leave it out as well.
    """
    if package.parent.name != "overrides":
        subprocess.run(["shfmt", "--write", "PKGBUILD"], cwd=package, check=True)
    srcinfo = subprocess.run(
        ["makepkg", "--printsrcinfo"], cwd=package, capture_output=True, text=True, check=True
    )
    (package / ".SRCINFO").write_text(srcinfo.stdout)


def run_online(checkout: Checkout, packages: Sequence[str], update: bool) -> int:
    """For each package that pins something, whether its pins are what its version names, online.

    The upstream commit its pkgver was published from, and what a PKGBUILD's _pins_lookup prints
    (submodule commits, branch heads, versions of other packages); with update, rewrite stale ones
    and refresh the checksums and .SRCINFO.
    """
    if update:
        require("pins --update", [("updpkgsums", "pacman-contrib"), ("shfmt", "shfmt")])
    status = 0
    for name in checkout.select(packages):
        package = checkout.root / name
        pins = resolve_pins(checkout, name)
        if not pins:
            continue
        changed = False
        good = 0
        for pin, new in pins:
            current = pin_value(package / "PKGBUILD", pin)
            if not new:
                print(f"{name:<38} {pin} unresolved (current {short_pin(current)})")
            elif new == current:
                good += 1
            elif update:
                set_pin(package / "PKGBUILD", pin, new)
                changed = True
                print(f"{name:<38} {pin} updated {short_pin(current)} -> {short_pin(new)}")
            else:
                print(f"{name:<38} {pin} STALE {short_pin(current)} -> {short_pin(new)}")
        if good == len(pins):
            if good == 1:
                print(f"{name:<38} ok {pins[0][0]} {short_pin(pins[0][1])}")
            else:
                print(f"{name:<38} ok, {good} pins")
        if changed and not finish(name, package, checksums=True):
            status = 1
    return status


def run_pins(checkout: Checkout, packages: Sequence[str]) -> int:
    """That a _commit is the commit a pkgver like git describe's (….r83.g4b8b3d3) names, offline."""
    status = 0
    for package in checkout.select([name.removesuffix("/PKGBUILD") for name in packages]):
        pkgbuild = checkout.root / package / "PKGBUILD"
        pkgver, commit = pin_value(pkgbuild, "pkgver"), pin_value(pkgbuild, "_commit")
        match = re.search(r"\.g([0-9a-f]{7,40})$", pkgver)
        if match and commit and not commit.startswith(match[1]):
            print(
                f"{package}/PKGBUILD: _commit {short_pin(commit)} isn't the commit pkgver names, "
                f"{match[1]}: ./aur-packages pins --update {package}"
            )
            status = 1
    return status


def next_pkgrel(pkgrel: str) -> str:
    """The pkgrel of a new pkgver: 1, or 0.1 for one that sits above another package at the same pkgver
    (X.1, see CONTRIBUTING.md), so that it stays below that one's release of the new pkgver too."""
    return "1" if re.fullmatch(r"[0-9]+", pkgrel) else "0.1"


def set_version(pkgbuild: Path, pkgver: str, new: str, pkgrel: str) -> str:
    """Set pkgver and pkgrel in a PKGBUILD, as pkgctl version upgrade does: only on lines that hold them
    as they are (pkgver=1.2, not pkgver=$_ver), and not with a pkgver() function, which sets its own.
    Why it can't, empty if it did."""
    text = pkgbuild.read_text()
    if re.search(r"^pkgver\(\)", text, re.MULTILINE):
        return "it has a pkgver() function"
    old = re.compile(rf"^pkgver=([\"']?){re.escape(pkgver)}\1$", re.MULTILINE)
    if len(old.findall(text)) != 1:
        return f"no pkgver={pkgver} line of its own (non-standard pkgver declaration)"
    if len(re.findall(r"^pkgrel=[0-9.]+$", text, re.MULTILINE)) != 1:
        return "no pkgrel= line of its own (non-standard pkgrel declaration)"
    text = old.sub(lambda match: f"pkgver={match[1]}{new}{match[1]}", text)
    pkgbuild.write_text(re.sub(r"^pkgrel=[0-9.]+$", f"pkgrel={pkgrel}", text, flags=re.MULTILINE))
    return ""


def run_upgrade(checkout: Checkout, packages: Sequence[str]) -> int:
    """Upgrade the outdated packages to their latest upstream version, with their pins.

    Which ones are outdated comes from the update check (one nvchecker run, see updates.versions); each
    then gets the new pkgver and pkgrel 1 (or 0.1, next_pkgrel), as pkgctl version upgrade would, and
    its .SRCINFO, its pins moved to the new version's, and its checksums. Fails if a pin couldn't be
    moved, as the package would build the old sources under the new version.
    """
    require(
        "upgrade",
        [
            ("nvchecker", "nvchecker"),
            ("vercmp", "pacman"),
            ("updpkgsums", "pacman-contrib"),
            ("shfmt", "shfmt"),
        ],
    )
    from aur_packages import updates

    checked = updates.checked_packages(checkout, packages)
    if not checked:
        return 0
    results = updates.versions(checkout, checked)
    if isinstance(results, str):
        print(f"nvchecker failed: {results}", file=sys.stderr)
        return updates.EXIT_FAILURE
    unresolved, failed, upgraded = [], False, []
    for result in results:
        if result["status"] == "failure":
            print(f"{result['pkgbase']}: check failed: {updates.short(result['message'])}", file=sys.stderr)
            failed = True
    # versions reports the packages in their order, one each
    for name, result in zip(checked, results, strict=True):
        if not result["out_of_date"]:
            continue
        package = checkout.root / name
        srcinfo = Srcinfo.load(package)
        current, pkgrel = srcinfo.first("pkgver"), srcinfo.first("pkgrel")
        new, new_pkgrel = result["upstream_version"], next_pkgrel(srcinfo.first("pkgrel"))
        if problem := set_version(package / "PKGBUILD", current, new, new_pkgrel):
            print(f"{name}: can't upgrade to {new}: {problem}", file=sys.stderr)
            failed = True
            continue
        print(f"{name} {current}-{pkgrel} -> {new}-{new_pkgrel}")
        if new_pkgrel != "1":
            print(f"  pkgrel {new_pkgrel}, below the next release of what it replaces: check its comment")
        # The lookups read the version from .SRCINFO: with the old one there, they'd find the pins of the
        # old version, the ones the PKGBUILD has, and leave them as they are
        try:
            refresh(package)
        except subprocess.CalledProcessError as error:
            print(
                f"{name}: {error.cmd[0]} failed: its version is set, but not its pins, checksums or .SRCINFO",
                file=sys.stderr,
            )
            failed = True
            continue
        for pin, value in resolve_pins(checkout, name):
            old = pin_value(package / "PKGBUILD", pin)
            if not value:
                print(
                    f"  couldn't resolve {pin} of {name}'s new version, left at {short_pin(old)}",
                    file=sys.stderr,
                )
                unresolved.append(f"{name} {pin}")
            elif value != old:
                set_pin(package / "PKGBUILD", pin, value)
                print(f"  {pin} {short_pin(old)} -> {short_pin(value)}")
        if not finish(name, package, checksums=True):
            failed = True
            continue
        upgraded.append(name)
    if not upgraded and not failed:
        print("All packages are up to date")
    # What the new versions contain of the fixes the packages refer to, e.g. backports that can go
    if upgraded:
        print("\nThe upstream references of the upgraded packages, against their new versions:")
        sys.stdout.flush()
        upstream.run_upstream(checkout, upgraded)
    if unresolved:
        print(
            "Pins left at the old version, e.g. after GitHub's rate limit; run ./aur-packages pins --update "
            "on the packages later, or set them by hand:",
            file=sys.stderr,
        )
        for entry in unresolved:
            print(f"  {entry}", file=sys.stderr)
    return 1 if unresolved or failed else 0
