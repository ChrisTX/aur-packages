"""Building packages with their dependencies from this repository, in clean chroots (devtools, chroot.py).

Builds go into a private throwaway repository, from which each build resolves the packages built
before it, so they don't touch the system's aurutils repository; build --add adds them to that one at
the end, and sync does that for what it plans, ours and the AUR's alike.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pkgkiln import chroot, keys, maintainers, overrides, plugins, repodb, sources
from pkgkiln import system as system_side
from pkgkiln.repo import AUR, OVERRIDES, Checkout, SelectionError, kind, package_name
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.tools import require

REPO_NAME = "aur-build"
CROSS_NAME = "aur-build-aarch64"
DEVTOOLS = Path("/usr/share/devtools")
MAKEPKG_CONF = DEVTOOLS / "makepkg.conf.d" / "x86_64.conf"
# The key of the Arch Linux ARM build system, which signs its images
ALARM_KEY = "68B3537F39A313B3E574D06777193F152BDBE6A6"
# Arch Linux 32's master keys, the trusted ones of archlinux32-keyring (archlinux32-trusted), which
# certify its packagers' keys: Erich Eckner, Balló György, Polichronucci, Tyler Dence, Andreas Baumann
ARCHLINUX32_MASTER_KEYS = (
    "194E37A47A4C671807BACB37B1117BC1094EA6E9",
    "CE0BDE71A759A87F23F0F7D8B61DBCE10901C163",
    "A0B250C0FC9FC079EC04ADB7A50C0F20AEC3AF00",
    "D92CDDC155BCC8F550B5FCEC30AB721FE7400FCD",
    "C426F2CED2D759ECEA1FA78A4BA3B2E330891150",
)
ARCHLINUX32_MIRROR = "https://mirror.archlinux32.org/$arch/$repo"
# The targets of build --target: the CARCH their packages are for, and what they do
TARGETS = {
    "aarch64": ("aarch64", "cross-builds for aarch64"),
    "aarch64-native": ("aarch64", "builds in Arch Linux ARM under QEMU"),
    "i686": ("i686", "builds in Arch Linux 32"),
}
# The packages of the commands $AUR_PACMAN_AUTH may name
AUTH_PACKAGES = {"sudo": "sudo", "sudo-rs": "sudo-rs", "run0": "systemd", "doas": "opendoas"}
DEPENDS = re.compile(r"^(depends|makedepends|checkdepends)(_\w+)?$")
# What a build that carried on past failures leaves in the staging folder (Outcome)
OUTCOME = "outcome.json"


class BuildError(Exception):
    """A build step that failed; its exit code is the command's."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def srcinfo_lines(package: Path) -> list[tuple[str, str]]:
    """The keys and values of a .SRCINFO in their order, of every section."""
    lines = []
    for line in (package / ".SRCINFO").read_text().splitlines():
        key, separator, value = line.strip().partition(" = ")
        if separator:
            lines.append((key, value))
    return lines


def bare(name: str) -> str:
    """A dependency's name without its version constraint or description."""
    return re.split(r"[<>=:]", name, maxsplit=1)[0]


def edges(checkout: Checkout, alias: dict[str, str]) -> set[tuple[str, str]]:
    """(dependency, dependent) for every build dependency on another package of this repository.

    depends, makedepends and checkdepends, of any architecture. A package's own name wins over what
    others provide, e.g. dotnet-build-deps-10.0 over the dotnet-build-deps-10.0-bin that provides it,
    and of several that provide a name, one built from source over a -bin one, e.g. dotnet-build-deps
    (Arch Linux's current .NET) over dotnet-build-deps-11.0-bin for dotnet-build-deps-11.0; alias
    redirects names, as --dotnet-bin and --nuget-bin do.
    """
    folders = checkout.package_dirs()
    name_dir: dict[str, str] = {}
    provided: set[str] = set()
    for folder in folders:
        for key, value in srcinfo_lines(checkout.root / folder):
            name = bare(value)
            if not name:
                continue
            if key == "pkgname":
                name_dir[name] = folder
                provided.discard(name)
            elif key == "provides" and (name not in name_dir or name in provided):
                # A -bin package only provides what no other package does
                if name in provided and folder.endswith("-bin") and not name_dir[name].endswith("-bin"):
                    continue
                name_dir[name] = folder
                provided.add(name)
    name_dir.update(alias)
    result = set()
    for folder in folders:
        for key, value in srcinfo_lines(checkout.root / folder):
            if DEPENDS.match(key) and (dep := name_dir.get(bare(value))) and dep != folder:
                result.add((dep, folder))
    return result


def order(checkout: Checkout, roots: Sequence[str], graph: set[tuple[str, str]]) -> list[str]:
    """The roots and all their dependencies of this repository, dependencies first (tsort)."""
    deps: dict[str, list[str]] = {}
    for dep, dependent in sorted(graph):
        deps.setdefault(dependent, []).append(dep)
    seen: list[str] = []
    queue = list(roots)
    while queue:
        package = queue.pop(0)
        if package in seen:
            continue
        seen.append(package)
        queue += [d for d in deps.get(package, []) if d not in seen]
    induced = "".join(f"{a}\t{b}\n" for a, b in sorted(graph) if a in seen and b in seen)
    ordered = subprocess.run(
        ["tsort"], input=induced, capture_output=True, text=True, check=True
    ).stdout.split()
    # Packages without dependency edges don't appear in tsort's order; theirs is free
    return ordered + [p for p in seen if p not in ordered]


def dependants(targets: Sequence[str], graph: set[tuple[str, str]]) -> list[str]:
    """The packages of this repository that depend on the targets, directly or through others, to run
    or to build (the edges of edges()), sorted: what --dependants rebuilds with them, e.g. against a
    new version of a library, as their users get it. Not a -bin package whose package built from
    source is one of them, e.g. powershell-mmi-bin with powershell-mmi: the same, prebuilt."""
    found: set[str] = set()
    queue = list(targets)
    while queue:
        package = queue.pop()
        for dep, dependant in graph:
            if dep == package and dependant not in found and dependant not in targets:
                found.add(dependant)
                queue.append(dependant)
    chosen = {*found, *targets}
    return sorted(p for p in found if not (p.endswith("-bin") and p.removesuffix("-bin") in chosen))


def multilib(checkout: Checkout, package: str, graph: set[tuple[str, str]]) -> bool:
    """Whether a package builds against multilib: it or a dependency of ours needs lib32-* packages.

    Like Arch's multilib packages (pkgctl build --repo multilib), it builds in a container of its own
    with multilib and its toolchain (multilib-devel).
    """
    lib32 = re.compile(r"^\s*(depends|makedepends|checkdepends)(_x86_64)? = lib32-", re.MULTILINE)
    seen: set[str] = set()
    queue = [package]
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        if lib32.search((checkout.root / current / ".SRCINFO").read_text()):
            return True
        queue += [dep for dep, dependent in graph if dependent == current]
    return False


def aur_only_deps(checkout: Checkout, repoconf: Path, packages: Sequence[str]) -> list[str]:
    """The dependencies of the packages that only the AUR has.

    Neither a package of this repository (by name or provides), nor in the official repositories of a
    pacman.conf of devtools (with the host's sync databases, without dependency checks, which would
    weigh in the host's installed packages): e.g. lasso for sogo, or the .NET SDK of a -bin selector.
    """
    # This repository's packages, and those being built, e.g. the reviewed AUR clones of sync
    ours = {
        bare(value)
        for folder in [*checkout.package_dirs(), *packages]
        for key, value in srcinfo_lines(checkout.root / folder)
        if key in ("pkgname", "provides")
    }
    wanted = {
        bare(value)
        for folder in packages
        for key, value in srcinfo_lines(checkout.root / folder)
        if DEPENDS.match(key) and bare(value) and bare(value) not in ours
    }
    return sorted(
        name
        for name in wanted
        if subprocess.run(
            ["pacman", "--config", str(repoconf), "-Sddp", "--print-format", "%n", name],
            capture_output=True,
            check=False,
        ).returncode
    )


# A dependency with a version constraint, as pacman reads it: name, operator, version
CONSTRAINT = re.compile(r"^(?P<name>[^<>=:]+)(?P<op><=|>=|<|>|=)(?P<version>[^:]+)")


def constraints(checkout: Checkout, packages: Sequence[str]) -> dict[str, set[str]]:
    """The versioned dependencies of the packages, by name: (operator, version) for each."""
    found: dict[str, set[str]] = {}
    for folder in packages:
        for key, value in srcinfo_lines(checkout.root / folder):
            if DEPENDS.match(key) and (match := CONSTRAINT.match(value)):
                found.setdefault(match["name"], set()).add(match["op"] + match["version"])
    return found


def satisfies(version: str, constraint: str) -> bool:
    """Whether a version satisfies a constraint like >=6, as pacman compares them: without a pkgrel in
    the constraint, the version's pkgrel doesn't count."""
    match = re.match(r"^(<=|>=|<|>|=)(.+)$", constraint)
    if not match:
        return True
    op, wanted = match.groups()
    if "-" not in wanted.split(":")[-1]:
        version = version.rsplit("-", 1)[0] if "-" in version.split(":")[-1] else version
    order = int(
        subprocess.run(["vercmp", version, wanted], capture_output=True, text=True, check=True).stdout
    )
    return {"<": order < 0, "<=": order <= 0, "=": order == 0, ">=": order >= 0, ">": order > 0}[op]


def aur_query(kind: str, names: Sequence[str], by: str | None = None) -> list[dict[str, Any]]:
    """The AUR's results for names, one request (aur query)."""
    if not names:
        return []
    command = ["aur", "query", "-t", kind, *(["-b", by] if by else []), *names]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return list(json.loads(result.stdout).get("results", []))


def pkgkiln(
    wanted: dict[str, set[str]],
    query: Callable[[str, Sequence[str], str | None], list[dict[str, Any]]] = aur_query,
    provided: dict[str, str] | None = None,
) -> list[str]:
    """The AUR packages to build for dependencies only the AUR has, by name with their constraints.

    The package of the name, if its version satisfies them; else one that provides the name in a
    version that does, the newest, as pacman would take it: 'xeus>=6' is xeus6 (xeus=6.2.1), not the
    AUR's xeus 5.2.3. A name the AUR has no package of, nor one that satisfies, is left out.
    The providers come first, and provided gets the names they stand in for (xeus: xeus6): aur sync
    resolves the dependencies of the others through the AUR again (xeus-zmq's xeus>=6), with
    pacman's copy of the build's repository, which doesn't have the provider yet, so it has to
    ignore those names, which pacman then installs from the build's repository.
    """
    versions = {str(r["Name"]): str(r["Version"]) for r in query("info", sorted(wanted), None)}
    chosen, providers = set(), set()
    for name, wants in sorted(wanted.items()):
        if name in versions and all(satisfies(versions[name], c) for c in wants):
            chosen.add(name)
            continue
        if not wants:
            continue
        candidates = [str(r["Name"]) for r in query("search", [name], "provides")]
        best: tuple[str, str] | None = None
        for result in query("info", candidates, None):
            for entry in result.get("Provides") or []:
                match = re.match(r"^(?P<name>[^=]+)=(?P<version>.+)$", str(entry))
                if (
                    not match
                    or match["name"] != name
                    or not all(satisfies(match["version"], c) for c in wants)
                ):
                    continue
                if best is None or newer(match["version"], best[1]):
                    best = (str(result["Name"]), match["version"])
        if best:
            print(
                f">>> {name}{','.join(sorted(wants))}: {best[0]} provides {name}={best[1]}", file=sys.stderr
            )
            providers.add(best[0])
            if provided is not None:
                provided[name] = best[0]
    return sorted(providers) + sorted(chosen - providers)


# A package file as makepkg names it, NAME-PKGVER-PKGREL-ARCH and its PKGEXT: .pkg.tar, compressed
# with any of the compressions makepkg.conf offers, or not
PACKAGE_FILE = re.compile(r"^(?P<name>.+)-[^-]+-[^-]+-[^-]+\.pkg\.tar(\.(gz|bz2|xz|zst|lzo|lrz|lz4|lz|Z))?$")


def package_files(repo: Path, name: str | None = None) -> list[Path]:
    """The package files in a repository folder, sorted; with name, only those of that package."""
    return sorted(
        file
        for file in repo.glob("*.pkg.tar*")
        if (match := PACKAGE_FILE.match(file.name)) and name in (None, match["name"])
    )


def newest_builds(files: Sequence[Path]) -> list[Path]:
    """Package files without those of a package that has a newer version among them: a VCS package is
    built again by each run while it waits in the staging folder, at a version of its own."""
    newest: dict[str, tuple[str, Path]] = {}
    for file in files:
        name, pkgver, pkgrel, _ = file.name.rsplit("-", 3)
        version = f"{pkgver}-{pkgrel}"
        if name not in newest or repodb.vercmp(version, newest[name][0]) > 0:
            newest[name] = (version, file)
    return sorted(file for _, file in newest.values())


def repo_provides(repo: Path, name: str) -> bool:
    """Whether a package in a repository folder is called name or provides it."""
    pattern = re.compile(rf"^(pkgname|provides) = {re.escape(name)}([<>=].*)?$", re.MULTILINE)
    for file in package_files(repo):
        info = subprocess.run(
            ["bsdtar", "-xOf", str(file), ".PKGINFO"], capture_output=True, text=True, check=False
        )
        if pattern.search(info.stdout):
            return True
    return False


def devtools_pacman_conf(name: str, repo: Path, system: tuple[str, Path] | None = None) -> str:
    """A pacman.conf of devtools (extra.conf, …) with the private repository first, so its packages win,
    then the system's aurutils repository if given (--system-repo)."""
    out, inserted = [], False
    for line in (DEVTOOLS / "pacman.conf.d" / name).read_text().splitlines():
        if line.startswith("[") and line != "[options]" and not inserted:
            out += [f"[{REPO_NAME}]", "SigLevel = Never", f"Server = file://{repo}", ""]
            if system:
                out += [f"[{system[0]}]", "SigLevel = Never", f"Server = file://{system[1]}", ""]
            inserted = True
        out.append(line)
    return "\n".join(out) + "\n"


def alarm_pacman_conf(alarm: Path, repo: tuple[str, Path] | None = None) -> str:
    """The pacman.conf of the Arch Linux ARM root, with the mirrors (arch-nspawn writes the system's
    into the mirrorlist) and its own package cache; with a private repository first if given."""
    text = (
        f"[options]\nArchitecture = aarch64\nCacheDir = {alarm}/pkgcache\nHoldPkg = pacman glibc\n"
        "SigLevel = Required DatabaseOptional\nLocalFileSigLevel = Optional\nParallelDownloads = 5\n"
    )
    if repo:
        text += f"\n[{repo[0]}]\nSigLevel = Never\nServer = file://{repo[1]}\n"
    for name in ("core", "extra", "alarm", "aur"):
        text += f"\n[{name}]\nServer = http://mirror.archlinuxarm.org/$arch/$repo\n"
    return text


def target_block(conf: str, heading: str, target: str, lines: str) -> str:
    """A makepkg.conf with the lines of a target's builds at its end, under a comment.

    arch-nspawn copies the makepkg.conf into the root for each build, and the next one starts from
    the root's: the lines of the earlier builds are cut off first, by the start of their comment, as
    their end named the command differently before (./aur build).
    """
    start = conf.find(f"\n# {heading} (")
    return (conf if start < 0 else conf[:start]) + (
        f"\n# {heading} (./pkgkiln-dev build --target {target})\n{lines}"
    )


def alarm_makepkg_conf(alarm: Path) -> str:
    """The makepkg.conf of the native aarch64 builds, the root's, with CARCH exported.

    arch-nspawn would run setarch for a line starting with CARCH=, which an x86_64 kernel doesn't
    support for aarch64.
    """
    text = re.sub(
        r"^CARCH=", "export CARCH=", (alarm / "root" / "etc" / "makepkg.conf").read_text(), flags=re.MULTILINE
    )
    return target_block(
        text,
        "Native aarch64 build under QEMU",
        "aarch64-native",
        f'MAKEFLAGS="-j{os.cpu_count()}"\n'
        "# .NET's W^X double mapping fails under qemu-user\nexport DOTNET_EnableWriteXorExecute=0\n",
    )


def archlinux32_pacman_conf(
    a32: Path, repo: tuple[str, Path] | None = None, gpgdir: Path | None = None
) -> str:
    """The pacman.conf of the Arch Linux 32 root, like alarm_pacman_conf; with gpgdir, the keyring
    that mkarchroot verifies the packages of the new root with, from the host."""
    text = (
        f"[options]\nArchitecture = i686\nCacheDir = {a32}/pkgcache\nHoldPkg = pacman glibc\n"
        "SigLevel = Required DatabaseOptional\nLocalFileSigLevel = Optional\nParallelDownloads = 5\n"
    )
    if gpgdir:
        text += f"GPGDir = {gpgdir}\n"
    if repo:
        text += f"\n[{repo[0]}]\nSigLevel = Never\nServer = file://{repo[1]}\n"
    for name in ("core", "extra"):
        text += f"\n[{name}]\nServer = {ARCHLINUX32_MIRROR}\n"
    return text


def archlinux32_makepkg_conf(root_conf: str) -> str:
    """The makepkg.conf of the i686 builds, the root's.

    Its CARCH=i686 line stays: arch-nspawn runs the builds under setarch i686, so uname and the
    configure scripts that ask it see i686, which an x86_64 kernel runs natively.
    """
    return target_block(root_conf, "Native i686 build", "i686", f'MAKEFLAGS="-j{os.cpu_count()}"\n')


def repo_filename(database: Path, name: str) -> str:
    """The file name of a package in a repository's database (its desc's %FILENAME%)."""
    with tarfile.open(database) as archive:
        for member in archive:
            # NAME-PKGVER-PKGREL/desc
            if member.name.endswith("/desc") and member.name.removesuffix("/desc").rsplit("-", 2)[0] == name:
                content = archive.extractfile(member)
                desc = content.read().decode() if content else ""
                if match := re.search(r"^%FILENAME%\n(.+)$", desc, re.MULTILINE):
                    return match[1]
    raise BuildError(f"{name} isn't in {database}")


def repo_filenames(database: Path) -> set[str]:
    """The file names of all packages in a repository's database (their descs' %FILENAME%)."""
    names = set()
    with tarfile.open(database) as archive:
        for member in archive:
            content = archive.extractfile(member) if member.name.endswith("/desc") else None
            desc = content.read().decode() if content else ""
            if match := re.search(r"^%FILENAME%\n(.+)$", desc, re.MULTILINE):
                names.add(match[1])
    return names


def cross_makepkg_conf(alarm: Path) -> str:
    """The makepkg.conf of cross builds for aarch64: devtools' for x86_64 with Arch Linux ARM's flags.

    The packages compile against the root (ROOTFS_DIR); makepkg strips and splits off debug
    information with binutils for aarch64, as functions for its own calls, and as OBJCOPY and
    READELF for gdb-add-index. CARCH is exported for arch-nspawn, see alarm_makepkg_conf.
    """
    devtools = "".join(
        line for line in MAKEPKG_CONF.read_text().splitlines(True) if not line.startswith("CARCH=")
    )
    flags = subprocess.run(
        ["bash", "-c", 'source "$1" && declare -p CHOST CFLAGS CXXFLAGS LDFLAGS LTOFLAGS', "bash",
         str(alarm / "root" / "etc" / "makepkg.conf")],
        capture_output=True, text=True, check=True,
    ).stdout.replace("declare -- ", "")  # fmt: skip
    return devtools + (
        "\n# Cross build for aarch64 (./pkgkiln-dev build --target aarch64)\nexport CARCH=aarch64\n"
        + flags
        + f"export ROOTFS_DIR={alarm}/root\n"
        'strip() { aarch64-linux-gnu-strip "$@"; }\nobjcopy() { aarch64-linux-gnu-objcopy "$@"; }\n'
        "export OBJCOPY=aarch64-linux-gnu-objcopy READELF=aarch64-linux-gnu-readelf\n"
    )


# The checks of -fsanitize=undefined that both Clang and GCC know, without vptr, function and
# pointer-overflow (see sanitise_makepkg_conf)
UNDEFINED_CHECKS = (
    "alignment,bool,bounds,builtin,enum,float-cast-overflow,integer-divide-by-zero,"
    "nonnull-attribute,null,object-size,return,returns-nonnull-attribute,shift,"
    "signed-integer-overflow,unreachable,vla-bound"
)


def sanitise_makepkg_conf(makepkg_conf: Path, sanitisers: str) -> str:
    """The makepkg.conf of test builds with the sanitisers (address, undefined or both).

    undefined is spelt out as its checks (UNDEFINED_CHECKS), without those that don't work for
    libraries loaded into closed-source programs, like the plugins of game servers (vptr and function
    need the whole program's type information), or that LLVM's LTO can't build for 32-bit x86
    (pointer-overflow). Taking them out with -fno-sanitize instead fails with GCC, which has no
    function check and rejects the name, and some packages build with GCC.
    """
    checks = [UNDEFINED_CHECKS if name == "undefined" else name for name in sanitisers.split(",")]
    flags = f"-fsanitize={','.join(checks)} -fno-omit-frame-pointer"
    return makepkg_conf.read_text() + (
        f"\n# ./pkgkiln-dev build --sanitize={sanitisers}: test builds with the sanitisers\n"
        f'CFLAGS+=" {flags}"\nCXXFLAGS+=" {flags}"\nLDFLAGS+=" {flags}"\n'
        "export UBSAN_OPTIONS=print_stacktrace=1\n"
    )


@contextmanager
def pkgbuild_kept(package: Path) -> Iterator[None]:
    """The PKGBUILD as it was before a build. makepkg writes the version of a VCS package's pkgver()
    into it, also in a chroot, where makechrootpkg binds the folder as /startdir: that would leave
    a change in the checkout, and in the AUR's clones of sync, where the next checkout of a reviewed
    commit would fail."""
    path = package / "PKGBUILD"
    before = path.read_bytes()
    try:
        yield
    finally:
        if path.read_bytes() != before:
            path.write_bytes(before)


def built_already(package: Path, repo: Path, makepkg_conf: Path) -> bool:
    """Whether the packages a folder builds are in the repository already, in their current version.

    makepkg lists a -debug package whenever debug is on, but only builds one with debug symbols.
    """
    files = subprocess.run(
        ["makepkg", "--packagelist", "--config", str(makepkg_conf)],
        cwd=package,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    debug = Srcinfo.load(package).pkgbase + "-debug-"
    found = False
    for file in files:
        name = Path(file).name
        if (repo / name).exists():
            found = True
        elif not name.startswith(debug):
            return False
    return found


def builds_dir() -> Path:
    """Where the repositories of the builds go: in the cache ($XDG_CACHE_HOME/pkgkiln/builds),
    not in /tmp, often a tmpfs, so one kept after a failed build survives a reboot for --repo."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    folder = cache / "pkgkiln" / "builds"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def held_back(entries: dict[str, Any], unbuilt: dict[str, list[str]]) -> set[str]:
    """The packages built that a failed build may not add: those an unbuilt target depends on (its
    dependencies, by name or what they provide), what those depend on in turn, and the others of
    their pkgbases. A new version of a library would otherwise come under dependants still built
    against the old one; everything else of the build can go into the repository.

    entries: the build repository's packages (unneeded.Entry), unbuilt: the dependencies of each
    target that wasn't built.
    """
    from pkgkiln.unneeded import satisfiers

    by_base: dict[str, list[str]] = {}
    for name, entry in entries.items():
        by_base.setdefault(entry.base, []).append(name)
    held: set[str] = set()
    queue = [
        name for dependencies in unbuilt.values() for d in dependencies for name in satisfiers(d, entries)
    ]
    while queue:
        name = queue.pop()
        if name in held:
            continue
        held.add(name)
        queue += [n for d in entries[name].dependencies for n in satisfiers(d, entries)]
        queue += by_base[entries[name].base]
    return held


@dataclass
class Outcome:
    """What a build that carried on past failures left: the packages that failed, those skipped as they
    need one of them, with it, and the packages built that have to wait for them (held_back)."""

    failed: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    held: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, folder: Path) -> Outcome | None:
        """The one of a staging folder, if its last build carried on past failures to its end."""
        try:
            data = json.loads((folder / OUTCOME).read_text())
        except FileNotFoundError:
            return None
        return cls(list(data["failed"]), dict(data["skipped"]), list(data["held"]))

    def save(self, folder: Path) -> None:
        (folder / OUTCOME).write_text(json.dumps(asdict(self), indent=2) + "\n")

    def report(self) -> None:
        """What wasn't built or has to wait, on stderr."""
        if self.failed:
            print(f"Failed: {' '.join(self.failed)}", file=sys.stderr)
        for package, needed in self.skipped.items():
            print(f"Not built: {package}, which needs {needed}", file=sys.stderr)
        if self.held:
            print(
                f"Held back until those are built, as they need them: {' '.join(self.held)}", file=sys.stderr
            )


def without_held(files: Sequence[Path], outcome: Outcome | None) -> list[Path]:
    """Package files without those that have to wait."""
    held = set(outcome.held) if outcome else set()
    return [file for file in files if (match := PACKAGE_FILE.match(file.name)) and match["name"] not in held]


def package_names(folder: Path) -> set[str]:
    """The names a folder's packages have or provide."""
    return {bare(value) for key, value in srcinfo_lines(folder) if key in ("pkgname", "provides")}


def build_needs(folder: Path) -> list[str]:
    """What a folder's packages need, to run or to build."""
    return [value for key, value in srcinfo_lines(folder) if DEPENDS.match(key)]


def needs_unbuilt(folder: Path, unbuilt: dict[str, set[str]]) -> str | None:
    """The first of the packages not built (with the names they'd provide) that a folder needs."""
    needs = {bare(dependency) for dependency in build_needs(folder)}
    return next((package for package, names in unbuilt.items() if names & needs), None)


def add_built(
    checkout: Checkout,
    repo: Path,
    packages: Sequence[str],
    system: SystemRepo,
    build: Build,
    makepkg_conf: Path,
) -> None:
    """After a failed build, add to the system's repository what was built that's safe to add (see
    held_back), so it needn't wait for the build to be continued."""
    from pkgkiln.unneeded import read_database

    database = repo / f"{REPO_NAME}.db.tar.gz"
    if not database.exists():
        return
    entries = read_database(database)
    unbuilt = {
        folder: build_needs(checkout.root / folder)
        for folder in packages
        if not built_already(checkout.root / folder, repo, makepkg_conf)
    }
    held = held_back(entries, unbuilt)
    files = [
        repo / entry.filename
        for name, entry in entries.items()
        if name not in held and entry.filename and (repo / entry.filename).exists()
    ]
    if held:
        print(
            "Held back, as what failed or wasn't built depends on them: " + " ".join(sorted(held)),
            file=sys.stderr,
        )
    if files:
        system.add(files, bool(build.signing), build.remove)


def empty_database(repo: Path, name: str) -> None:
    """An empty database, so the first build can sync the repository before it has packages."""
    with tarfile.open(repo / f"{name}.db.tar.gz", "w:gz"):
        pass
    (repo / f"{name}.db").unlink(missing_ok=True)
    (repo / f"{name}.db").symlink_to(f"{name}.db.tar.gz")


def refresh_databases(repo: Path) -> None:
    """Give the databases of a kept repository the current time, so the containers fetch them again.

    The containers' roots are shared by every build, whose private repository has the same name, and
    pacman -Syu only fetches a database newer than its copy: after another build, it would keep that
    one's database, older than the kept repository's, and not find the packages built there.
    """
    for database in [
        *repo.glob("*.db.tar.gz"),
        *repo.glob("*.files.tar.gz"),
        *repo.glob("*/*.db.tar.gz"),
        *repo.glob("*/*.files.tar.gz"),
    ]:
        database.touch()


def auth() -> list[str]:
    """The command that runs another as root: what $AUR_PACMAN_AUTH names, like for aurutils (sudo,
    sudo-rs, run0, doas, with their options), else sudo."""
    return shlex.split(os.environ.get("AUR_PACMAN_AUTH", "")) or ["sudo"]


def as_root(command: Sequence[str]) -> None:
    subprocess.run([*auth(), *command], check=True)


def install_as_root(text: str, target: Path) -> None:
    """Write a file owned by root, through a temporary file of ours rather than stdin, which not every
    command of AUR_PACMAN_AUTH passes on."""
    with tempfile.NamedTemporaryFile("w", prefix="pkgkiln.") as file:
        file.write(text)
        file.flush()
        as_root(["install", "-m", "644", file.name, str(target)])


def download_cache(name: str) -> tuple[Path, Path]:
    """The folder of a root's downloads in the user's cache, and the GNUPGHOME that verifies them."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "pkgkiln" / name
    gnupg = cache / "gnupg"
    gnupg.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o700)
    gnupg.chmod(0o700)
    return cache, gnupg


def chroot_version() -> str:
    """The version of mkarchroot's marker (.arch-chroot), which arch-nspawn checks for."""
    return subprocess.run(
        ["bash", "-c", f"source {DEVTOOLS}/lib/archroot.sh && echo $CHROOT_VERSION"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def archlinux32_root(a32: Path) -> None:
    """Set up the Arch Linux 32 root in a32/root, unless it's there: the i686 builds run in it,
    natively. Arch Linux 32 has no current bootstrap tarball, so mkarchroot installs base-devel from
    its mirror, verified with the keyring of archlinux32-keyring, which a packager signs and the
    master keys of ARCHLINUX32_MASTER_KEYS have to certify."""
    if (a32 / "root").is_dir():
        return
    cache, gnupg = download_cache("archlinux32")
    core = ARCHLINUX32_MIRROR.replace("$arch", "i686").replace("$repo", "core")
    print(">>> Downloading Arch Linux 32's keyring", file=sys.stderr)
    subprocess.run(["curl", "-fL", "-o", str(cache / "core.db"), f"{core}/core.db"], check=True)
    package = repo_filename(cache / "core.db", "archlinux32-keyring")
    for file in (package, f"{package}.sig"):
        subprocess.run(["curl", "-fL", "-o", str(cache / file), f"{core}/{file}"], check=True)
    # Its keys, trusted only as far as the pinned master keys certify them
    keyring = cache / "keyring"
    shutil.rmtree(keyring, ignore_errors=True)
    keyring.mkdir()
    subprocess.run(["bsdtar", "-xf", str(cache / package), "-C", str(keyring), "usr/share/pacman/keyrings"], check=True)  # fmt: skip
    keyrings = keyring / "usr" / "share" / "pacman" / "keyrings"
    env = {**os.environ, "GNUPGHOME": str(gnupg)}
    subprocess.run(["gpg", "--batch", "--quiet", "--import", str(keyrings / "archlinux32.gpg")], env=env, check=True)  # fmt: skip
    subprocess.run(
        ["gpg", "--batch", "--import-ownertrust"],
        input="".join(f"{key}:6:\n" for key in ARCHLINUX32_MASTER_KEYS),
        text=True,
        env=env,
        check=True,
    )
    status = subprocess.run(
        ["gpg", "--batch", "--status-fd", "1", "--verify", str(cache / f"{package}.sig"), str(cache / package)],
        env=env, capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    if not re.search(r"^\[GNUPG:\] VALIDSIG ", status, re.MULTILINE) or not re.search(
        r"^\[GNUPG:\] TRUST_(FULLY|ULTIMATE)\b", status, re.MULTILINE
    ):
        raise BuildError(
            f"The signature of {cache / package} isn't valid, or not by a key Arch Linux 32's master keys certify"
        )
    print(f">>> Setting up the Arch Linux 32 root in {a32}/root", file=sys.stderr)
    as_root(["install", "-d", "-m", "755", str(a32), str(a32 / "pkgcache")])
    # The keyring mkarchroot verifies the packages with, on the host
    setup_gpgdir, setup_conf = a32 / "gnupg", a32 / "pacman-setup.conf"
    as_root(["pacman-key", "--gpgdir", str(setup_gpgdir), "--init"])
    as_root(["pacman-key", "--gpgdir", str(setup_gpgdir), "--populate-from", str(keyrings), "--populate", "archlinux32"])  # fmt: skip
    install_as_root(archlinux32_pacman_conf(a32, gpgdir=setup_gpgdir), setup_conf)
    as_root(["mkarchroot", "-C", str(setup_conf), "-c", str(a32 / "pkgcache"), str(a32 / "root"),
             "base-devel", "archlinux32-keyring"])  # fmt: skip
    # And the root's own, for its upgrades
    conf = a32 / "pacman.conf"
    install_as_root(archlinux32_pacman_conf(a32), conf)
    as_root(["arch-nspawn", "-C", str(conf), str(a32 / "root"), "sh", "-c",
             "pacman-key --init && pacman-key --populate archlinux32"])  # fmt: skip


def alarm_root(alarm: Path) -> None:
    """Set up the Arch Linux ARM root in alarm/root, unless it's there: the native builds run in it
    (under QEMU), the cross builds compile against it. From archlinuxarm.org's latest image, checked
    against its build system's key, without kernel and firmware, with base-devel, and without the
    image's user."""
    if (alarm / "root").is_dir():
        remove_image_user(alarm)
        return
    cache, gnupg = download_cache("alarm")
    image, url = "ArchLinuxARM-aarch64-latest.tar.gz", "http://os.archlinuxarm.org/os"
    print(">>> Downloading the Arch Linux ARM image", file=sys.stderr)
    subprocess.run(
        [
            "curl",
            "-fL",
            "--remote-time",
            "-z",
            str(cache / image),
            "-o",
            str(cache / image),
            f"{url}/{image}",
        ],
        check=True,
    )
    subprocess.run(["curl", "-fL", "-o", str(cache / f"{image}.sig"), f"{url}/{image}.sig"], check=True)
    env = {**os.environ, "GNUPGHOME": str(gnupg)}
    if subprocess.run(
        ["gpg", "--batch", "--list-keys", ALARM_KEY], env=env, capture_output=True, check=False
    ).returncode:
        subprocess.run(
            ["gpg", "--batch", "--keyserver", "hkps://keyserver.ubuntu.com", "--recv-keys", ALARM_KEY],
            env=env,
            check=True,
        )
    # A good signature by that key: its fingerprint ends the VALIDSIG status line
    status = subprocess.run(
        ["gpg", "--batch", "--status-fd", "1", "--verify", str(cache / f"{image}.sig"), str(cache / image)],
        env=env, capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    if not re.search(rf"^\[GNUPG:\] VALIDSIG .* {ALARM_KEY}$", status, re.MULTILINE):
        raise BuildError(f"The signature of {cache / image} isn't valid")
    print(f">>> Setting up the Arch Linux ARM root in {alarm}/root", file=sys.stderr)
    as_root(["install", "-d", "-m", "755", str(alarm / "root"), str(alarm / "pkgcache")])
    as_root(["bsdtar", "-xpf", str(cache / image), "-C", str(alarm / "root")])
    conf = alarm / "pacman.conf"
    install_as_root(alarm_pacman_conf(alarm), conf)
    as_root(["systemd-nspawn", "-q", "-D", str(alarm / "root"), "sh", "-c",
             "pacman-key --init && pacman-key --populate archlinuxarm"])  # fmt: skip
    install_as_root(chroot_version(), alarm / "root" / ".arch-chroot")
    # -s: arch-nspawn would run setarch aarch64 for the CARCH of the image's makepkg.conf
    as_root(["arch-nspawn", "-s", "-C", str(conf), str(alarm / "root"), "sh", "-c",
             'pacman -Rdd --noconfirm linux-aarch64 $(pacman -Qqs "^linux-firmware") && pacman -Syu --noconfirm --needed base-devel'])  # fmt: skip
    remove_image_user(alarm)


def remove_image_user(alarm: Path) -> None:
    """Remove the user of Arch Linux ARM's image, alarm, from the root, which has the uid 1000.

    makechrootpkg adds its builduser with the builder's uid, often 1000 as well: sudo then knows the
    uid as alarm, so builduser's rule for pacman doesn't apply, and makepkg can't install the
    makedepends (sudo asks for a password). makechrootpkg copies the root for each build.
    """
    if re.search(r"^alarm:", (alarm / "root" / "etc" / "passwd").read_text(), re.MULTILINE):
        print(f">>> Removing the image's user alarm from {alarm}/root", file=sys.stderr)
        as_root(["systemd-nspawn", "-q", "-D", str(alarm / "root"), "userdel", "--remove", "alarm"])


@dataclass
class SystemRepo:
    """The system repository: a repository of pacman.conf with a file:// server, the one named, else
    $AUR_REPO's, else the only one (as aur repo picks it)."""

    name: str
    root: Path
    db: Path

    @classmethod
    def find(cls, name: str | None = None) -> SystemRepo:
        local = local_repositories()
        wanted = name or os.environ.get("AUR_REPO") or ""
        if wanted:
            if wanted not in local:
                raise BuildError(f"{wanted} isn't a repository of pacman.conf with a file:// server")
        elif len(local) == 1:
            wanted = next(iter(local))
        else:
            found = ", ".join(local) or "none"
            raise BuildError(
                f"Not one repository with a file:// server in pacman.conf ({found}): set AUR_REPO"
            )
        root = local[wanted]
        link = root / f"{wanted}.db"
        db = link.resolve() if link.is_symlink() else link
        return cls(wanted, root, db)

    def signed(self) -> bool:
        return (self.root / f"{self.name}.db.sig").exists()

    def signing(self, requested: bool | None) -> bool:
        """Whether to sign: as --sign or --no-sign say, else if the database is or makepkg signs."""
        if requested is not None:
            return requested
        if self.signed():
            print(f"Signing the packages, the database of {self.name} is signed", file=sys.stderr)
            return True
        if makepkg_signs():
            print("Signing the packages, as makepkg does (sign in BUILDENV)", file=sys.stderr)
            return True
        return False

    def check(self, signing: bool) -> None:
        """Before the builds: a signed database needs signed packages."""
        if not signing and self.signed():
            raise BuildError(
                f"The database of {self.name} is signed, the packages need signing too (without --no-sign)"
            )

    def add(self, files: Sequence[Path], signing: bool, remove: bool = False) -> None:
        """Add package files, signed by the person running pkgkiln when signing, with remove
        deleting the files of the versions they replace (repo-add -R, as aur build -R), as one
        change (commit.py). Not pacman's copy of the database, as aur build --chroot doesn't:
        pacman -Syu syncs it."""
        from pkgkiln import commit  # here: commit imports this module

        self.check(signing)
        if signing:
            commit.sign_packages(list(files))
        else:
            for file in files:
                Path(f"{file}.sig").unlink(missing_ok=True)
        commit.commit(commit.Change(self.name, add=list(files), remove_replaced=remove), self)
        print(
            f"Added {len(files)} files to {self.name} ({self.root}), pacman -Syu installs them",
            file=sys.stderr,
        )

    def remove(self, names: Sequence[str], signing: bool) -> list[str]:
        """Take packages out of the database, with their files and signatures, as one change; the
        names it had."""
        from pkgkiln import commit  # here: commit imports this module

        self.check(signing)
        present = set(repo_names(self.db))
        removed = [name for name in names if name in present]
        commit.commit(commit.Change(self.name, remove=list(names), forget_missing=True), self)
        return removed

    @contextmanager
    def locked(self, wait: float = 3, attempts: int = 200) -> Iterator[None]:
        """repo-add's lock of the database (repodb.locked), as a BuildError where it isn't released."""
        try:
            with repodb.locked(self.db, wait, attempts):
                yield
        except repodb.DatabaseError as error:
            raise BuildError(str(error)) from error

    def remove_unlisted(self) -> list[Path]:
        """Delete the package files and signatures the database doesn't list (repo clean), as one
        change; the files deleted, where the change was applied in-process."""
        from pkgkiln import commit  # here: commit imports this module

        removed = commit.commit(commit.Change(self.name, clean=True), self).cleaned
        if removed:
            print(
                f"Removed {len(removed)} files of {self.name} that its database doesn't list: "
                + " ".join(path.name for path in removed),
                file=sys.stderr,
            )
        return removed


def local_repositories() -> dict[str, Path]:
    """The repositories of pacman.conf whose first server is a file:// one, with their folders."""
    names = subprocess.run(["pacman-conf", "--repo-list"], capture_output=True, text=True, check=True).stdout
    found = {}
    for name in names.split():
        servers = subprocess.run(
            ["pacman-conf", f"--repo={name}", "Server"], capture_output=True, text=True, check=True
        ).stdout.split()
        if servers and servers[0].startswith("file://"):
            found[name] = Path(urllib.parse.unquote(servers[0].removeprefix("file://"))).resolve()
    return found


def repo_names(database: Path) -> set[str]:
    """The package names of a repository's database."""
    from pkgkiln.unneeded import read_database  # here: unneeded imports this module

    return set(read_database(database))


def build_as_build_user(
    system: SystemRepo, registry: Path, build: Build, names: Sequence[str] = (), planned: Sequence[str] = ()
) -> int:
    """For a repository that belongs to root: build as the build user, from the installed package, in
    its clone of the registry, into the repository's staging folder (build --stage)."""
    command = ["/usr/bin/pkgkiln", "build", "--stage"]
    command += ["--testing"] if build.testing else []
    command += ["-K"] if build.fetch_keys else []
    command += [argument for folder in planned for argument in ("--planned", folder)]
    command += list(names)
    # In the clone, which the launcher takes for the checkout to work on
    return system_side.stoppable(system_side.as_build_user(command, cwd=registry), cwd=registry)


def publish_staged(system: SystemRepo, remove: bool) -> int:
    """Publish what the build user staged for a repository: copies of its package files, signed by
    the person running pkgkiln in a folder of theirs, as one change (repo commit); then the build
    user empties its staging folder, so nothing is published twice, but for what has to wait for a
    package that failed (Outcome)."""
    from pkgkiln import commit  # here: commit imports this module

    staged = system_side.staging(system.name)
    outcome = Outcome.load(staged)
    files = without_held(newest_builds(package_files(staged)), outcome) if staged.is_dir() else []
    if not files:
        print(f"Nothing staged for {system.name}", file=sys.stderr)
        return 0
    with tempfile.TemporaryDirectory(prefix="pkgkiln-publish-") as folder:
        copies = []
        for file in files:
            copy = Path(folder) / file.name
            shutil.copyfile(file, copy)
            copies.append(copy)
        commit.sign_packages(copies)
        commit.commit(commit.Change(system.name, add=copies, remove_replaced=remove), system)
    if outcome and outcome.held:
        # Out of its database first, which the next build resolves dependencies from
        listed = sorted(repo_names(staged / f"{REPO_NAME}.db.tar.gz") - set(outcome.held))
        commands = [["repo-remove", "-q", str(staged / f"{REPO_NAME}.db.tar.gz"), *listed]] if listed else []
        gone = [*without_held(package_files(staged), outcome), staged / OUTCOME]
        commands.append(["rm", "-f", "--", *map(str, gone)])
    else:
        commands = [["find", str(staged), "-mindepth", "1", "-delete"]]
    for command in commands:
        subprocess.run(system_side.as_build_user(command), check=True)
    # The preparation's summary goes with it: nothing is ready any more, and the review is done
    summary = system_side.summary_file(system.name)
    subprocess.run(system_side.as_build_user(["rm", "-f", "--", str(summary)]), check=True)
    print(f"Added {len(files)} files to {system.name}, pacman -Syu installs them", file=sys.stderr)
    return 0


def makepkg_signs() -> bool:
    """Whether makepkg signs: sign in BUILDENV, from its configuration as makepkg loads it, and as
    makepkg reads it, the last of sign and !sign winning (e.g. BUILDENV+=(sign) in the user's)."""
    script = "set +u; source /usr/share/makepkg/util.sh; load_makepkg_config; check_buildenv sign y"
    return subprocess.run(["bash", "-c", script], capture_output=True, check=False).returncode == 0


def uses_testing() -> bool:
    """Whether pacman.conf enables Arch Linux's testing repositories."""
    repos = subprocess.run(
        ["pacman-conf", "--repo-list"], capture_output=True, text=True, check=True
    ).stdout.split()
    return any(re.fullmatch(r"(core|extra|multilib)-testing", repo) for repo in repos)


@dataclass
class Build:
    """The settings of a build, from its options."""

    method: str = "chroot"
    install: bool = False
    dry_run: bool = False
    keep: bool = False
    add: bool = False
    signing: bool | None = None
    # Delete the files of the versions --add replaces (repo-add -R)
    remove: bool = False
    dotnet_bin: bool = False
    nuget_bin: bool = False
    testing: bool = False
    sanitise: str = ""
    target: str = ""
    reuse: str = ""
    fetch_keys: bool = False
    # Also build what depends on the targets, as targets (dependants())
    dependants: bool = False
    # Build into the system repository's staging folder, kept, nothing added (as the build user)
    stage: bool = False
    # Dependencies from the system's aurutils repository: None for the default, with --add
    system_repo: bool | None = None
    system: tuple[str, Path] | None = None
    targets: list[str] = field(default_factory=list)
    alias: dict[str, str] = field(default_factory=dict)
    preinstall: list[str] = field(default_factory=list)


def cross_ready(package: Path) -> bool:
    """Whether a cross build can build a package for aarch64: the cross makepkg.conf only sets CARCH,
    so a PKGBUILD that compiles has to build for it itself, else its compilers build for x86_64,
    without an error. Ready: one that builds nothing (prebuilt sources, a selector), one that follows
    $CARCH (a .NET RID, Node's architecture) or compiles for the Arch Linux ARM root ($ROOTFS_DIR),
    and one with sources or other arrays of its own for aarch64. cross_built checks the result."""
    if "aarch64" not in architectures(package):
        return True
    pkgbuild = (package / "PKGBUILD").read_text()
    return (
        not re.search(r"^build\(\)", pkgbuild, re.MULTILINE)
        or re.search(r"\$\{?(CARCH|ROOTFS_DIR)\b", pkgbuild) is not None
        or re.search(r"^\w+_aarch64=", pkgbuild, re.MULTILINE) is not None
    )


# The machine of an ELF file (e_machine), for the architectures a cross build could put into a package
ELF_MACHINES = {3: "i386", 62: "x86_64", 183: "aarch64"}


def cross_built(package_file: Path) -> list[str]:
    """The files of a package cross-built for aarch64 that are ELF files for x86, which cross_ready
    let through: a PKGBUILD that compiles for the build host after all."""
    wrong = []
    with tarfile.open(package_file) as archive:
        for member in archive:
            if not member.isfile() or member.size < 20:
                continue
            content = archive.extractfile(member)
            header = content.read(20) if content else b""
            if header[:4] != b"\x7fELF":
                continue
            # e_machine: 2 bytes at offset 18, in the file's byte order (EI_DATA, 1: little endian)
            machine = int.from_bytes(header[18:20], "little" if header[5] == 1 else "big")
            if ELF_MACHINES.get(machine) in ("i386", "x86_64"):
                wrong.append(f"{member.name} ({ELF_MACHINES[machine]})")
    return wrong


def check_cross_built(folder: Path, cross_repo: Path) -> None:
    """Fail when a package cross-built for aarch64 has programs or libraries for x86."""
    srcinfo = Srcinfo.load(folder)
    for name in srcinfo.packages:
        for package_file in cross_repo.glob(f"{name}-{srcinfo.version()}-aarch64.pkg.tar.*"):
            if package_file.name.endswith(".sig"):
                continue
            if wrong := cross_built(package_file):
                raise BuildError(
                    f"{package_file.name} was cross-built with files for x86, so its PKGBUILD doesn't "
                    f"build for aarch64 itself: {', '.join(wrong[:5])}. Build it with --target "
                    "aarch64-native instead"
                )


def architectures(package: Path) -> list[str]:
    """The architectures of a package, of its pkgbase and its packages."""
    return [value for key, value in srcinfo_lines(package) if key == "arch"]


def builds_for(package: Path, carch: str) -> bool:
    """Whether a package builds for a CARCH: it's in its arch, or the package is for any."""
    arches = architectures(package)
    return carch in arches or "any" in arches


def provided_names(checkout: Checkout, folder: str) -> set[str]:
    """What a package provides and isn't called itself."""
    lines = srcinfo_lines(checkout.root / folder)
    own = {bare(value) for key, value in lines if key == "pkgname"}
    return {bare(value) for key, value in lines if key == "provides"} - own


def roots(checkout: Checkout, names: Sequence[str]) -> list[str]:
    """Each argument a group of the PKGBUILDs (groups=()), expanded to its packages, or a package. A
    group's member that a package given provides is left out, and what the members depend on comes
    from the build's dependencies, so build powershell-extra powershell-lts builds PSES and DSC
    against LTS, and no powershell next to it (pacman's rules for providers)."""
    groups = checkout.groups()
    given: list[str] = []
    for name in names:
        name = name.rstrip("/")
        if name in groups:
            continue
        if (folder := checkout.package_dir(name)) is None:
            raise SelectionError(f"Not a group or package: {name}")
        given.append(folder)
    provided = {provided for folder in given for provided in provided_names(checkout, folder)}
    result: list[str] = []
    for name in names:
        name = name.rstrip("/")
        if name not in groups:
            result.append(checkout.package_dir(name) or name)
            continue
        for folder in groups[name]:
            if package_name(folder) in provided:
                continue
            result.append(folder)
    return list(dict.fromkeys(result))


def provider_aliases(
    checkout: Checkout, targets: Sequence[str], system: tuple[str, Path] | None
) -> dict[str, str]:
    """Which package of ours satisfies a name it provides, by pacman's rules: a target that provides
    it; else one the system's repository has, where it hasn't the package named like it. The package
    named like a name takes it otherwise (edges)."""
    alias: dict[str, str] = {}
    for folder in targets:
        for name in provided_names(checkout, folder):
            alias.setdefault(name, folder)
    if system is not None:
        from pkgkiln.unneeded import read_database  # here: unneeded imports this module

        database = system[1] / f"{system[0]}.db"
        in_repository = set(read_database(database)) if database.exists() else set()
        for folder in checkout.package_dirs():
            lines = srcinfo_lines(checkout.root / folder)
            if not {bare(value) for key, value in lines if key == "pkgname"} & in_repository:
                continue
            for name in provided_names(checkout, folder):
                if name not in in_repository:
                    alias.setdefault(name, folder)
    return alias


def against_testing(build: Build) -> None:
    """Build for the system's repository against the repositories the system uses: a package built
    against stable can depend on a library soname testing has replaced."""
    if uses_testing():
        if not build.testing:
            print(
                "The system uses the testing repositories, building against them (--testing)",
                file=sys.stderr,
            )
            build.testing = True
    elif build.testing:
        raise BuildError("--testing builds against the testing repositories, which the system doesn't use")


def validate(build: Build) -> SystemRepo | None:
    """The combinations of options a build can't do, and what --add and --target imply; the system's
    repository for --add."""
    if build.target and build.target not in TARGETS:
        raise BuildError(
            f"Unknown target: {build.target} ("
            + ", ".join(f"{name} {what}" for name, (_, what) in TARGETS.items())
            + ")"
        )
    if build.method == "local" and (
        build.dotnet_bin or build.nuget_bin or build.testing or build.target or build.reuse
    ):
        raise BuildError(
            "--dotnet-bin, --nuget-bin, --testing, --target and --repo need a chroot build, a local one uses what's installed"
        )
    tools = [("makepkg", "pacman")]
    if build.method == "chroot":
        tools += [("aur", "aurutils"), ("makechrootpkg", "devtools"), ("arch-nspawn", "devtools")]
    if build.add:
        tools += [("aur", "aurutils"), ("repo-add", "pacman"), ("gpg", "gnupg")]
    if build.target:
        # And the command that runs the setup of the target's root as root
        command = auth()[0]
        tools += [("curl", "curl"), ("gpg", "gnupg"), (command, AUTH_PACKAGES.get(command, command))]
    require("build", tools)
    # Programs for aarch64 run in the Arch Linux ARM root under QEMU, registered with binfmt_misc
    if build.target.startswith("aarch64") and not Path("/proc/sys/fs/binfmt_misc/qemu-aarch64").exists():
        raise BuildError(
            "--target needs QEMU for aarch64 programs: qemu-user-static-binfmt, then systemctl restart systemd-binfmt"
        )
    if build.sanitise:
        for sanitiser in build.sanitise.split(","):
            if sanitiser not in ("address", "undefined"):
                raise BuildError(
                    f"Unknown sanitiser: {sanitiser} (address, undefined or both, comma-separated)"
                )
        if build.method == "local" or build.target:
            raise BuildError("--sanitize needs a chroot build for x86_64")
        # The test builds are no use without their packages
        build.keep = True
    if build.signing is not None and not build.add:
        raise BuildError("--sign and --no-sign are for the packages --add adds")
    if build.remove and not build.add:
        raise BuildError("--remove is for the packages --add adds")
    system: SystemRepo | None = None
    if build.add:
        if build.method == "local" or build.sanitise or build.target:
            raise BuildError(
                "--add needs a chroot build for x86_64, without --sanitize (test builds aren't to be installed)"
            )
        system = SystemRepo.find()
        build.signing = system.signing(build.signing)
        if not build.dry_run:
            system.check(build.signing)
    # --stage builds for the system's repository as well, as the build user
    if build.add or build.stage:
        against_testing(build)
    if build.testing and build.target:
        raise BuildError("--testing is for Arch Linux's testing repositories, not those of its ports")
    if build.target and os.uname().machine != "x86_64":
        raise BuildError(f"--target is for x86_64 hosts, build natively on {os.uname().machine}")
    return system


def fetch_sources(folder: Path) -> None:
    """The package's GitHub archives, before makepkg downloads the rest: rebuilt from git where
    GitHub refuses them (see sources)."""
    try:
        sources.fetch(folder)
    except sources.SourceError as error:
        raise BuildError(f"pkgkiln: {folder.name}: {error}") from None


def run(command: list[str], cwd: Path | None = None) -> None:
    """A command whose output goes to the terminal, which has to succeed: what failed, after it."""
    result = subprocess.run(command, cwd=cwd, check=False)
    if result.returncode:
        where = f"{cwd.name}: " if cwd else ""
        raise BuildError(
            f"pkgkiln: {where}{' '.join(command[:2])} failed with exit code {result.returncode}",
            result.returncode,
        )


def run_build(
    checkout: Checkout, names: Sequence[str], build: Build, planned: Sequence[str] | None = None
) -> int:
    """Build packages or groups and their dependencies in order: see the module's docstring; with
    planned, those folders in that order (build_all)."""
    if not names and planned is None:
        print("pkgkiln build: expected groups or packages (pkgkiln help build)", file=sys.stderr)
        return 2
    # The private repository's files, the packages, and the copies --add puts into the system's
    # repository are read by pacman's DownloadUser (alpm), whatever the user's umask (027 for a
    # dedicated aurutils user, say)
    os.umask(0o022)
    try:
        if build.add and not build.dry_run and not system_side.running_as_build_user():
            system = SystemRepo.find()
            if system_side.system_repository(system.name):
                # A repository that belongs to root: built by the build user, published by this person
                # sync plans in the build user's clone already: the same commit, not fetched again
                config = checkout.config()
                registry = (
                    checkout.root
                    if checkout.root.is_relative_to(system_side.REGISTRY_CLONES)
                    else system_side.registry_clone(config.name, config.remote)
                )
                against_testing(build)
                try:
                    status = build_as_build_user(system, registry, build, names, planned or ())
                except KeyboardInterrupt:
                    print(
                        f"Nothing published: what was built is kept in {system_side.staging(system.name)}, "
                        "where the next run continues",
                        file=sys.stderr,
                    )
                    raise
                outcome = Outcome.load(system_side.staging(system.name)) if status else None
                if status and outcome is None:
                    return status
                published = publish_staged(system, build.remove)
                if outcome:
                    outcome.report()
                return published or status
        if build.stage:
            # Of an earlier build; this one leaves its own once it's through
            (system_side.staging(SystemRepo.find().name) / OUTCOME).unlink(missing_ok=True)
        return build_all(checkout, names, build, planned)
    except BuildError as error:
        if str(error):
            print(error, file=sys.stderr)
        return error.code
    except subprocess.CalledProcessError as error:
        # A command run with check=True: what failed, with its output, if it was captured
        command = shlex.join(map(str, error.cmd)) if isinstance(error.cmd, (list, tuple)) else str(error.cmd)
        output = error.stderr or error.output or ""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        print(f"pkgkiln: {command} failed with exit code {error.returncode}", file=sys.stderr)
        if output.strip():
            print(output.rstrip(), file=sys.stderr)
        return error.returncode
    except keys.MissingKeys as error:
        print(error, file=sys.stderr)
        return 1


def build_all(
    checkout: Checkout, names: Sequence[str], build: Build, planned: Sequence[str] | None = None
) -> int:
    """Build packages with their dependencies; with planned, those folders as they are, in that
    order (absolute paths for folders outside the checkout, e.g. the reviewed AUR clones of sync),
    all of them targets."""
    if build.stage and (build.add or build.method != "chroot" or build.target or build.reuse):
        raise BuildError(
            "--stage builds in a chroot for x86_64, into the staging folder, without --add or --repo"
        )
    system = validate(build)
    # A native build runs everything in the root of the target's port (Arch Linux ARM under QEMU,
    # Arch Linux 32), a cross build compiles against Arch Linux ARM's
    native, cross = build.target in ("aarch64-native", "i686"), build.target == "aarch64"
    carch = TARGETS[build.target][0] if build.target else "x86_64"
    # The containers, apart from aurutils' own (/var/lib/aurbuild); testing ones of their own, as a
    # chroot upgraded to the testing repositories can't go back
    base = Path(os.environ.get("AUR_BUILD_CHROOT", "/var/lib/pkgkiln-chroot"))
    suffix = "-testing" if build.testing else ""
    devtools_conf, multilib_conf = f"extra{suffix}.conf", f"multilib{suffix}.conf"
    chroot_dir, multilib_dir = base / f"x86_64{suffix}", base / f"multilib-x86_64{suffix}"
    alarm, cross_dir = base / "aarch64", base / "x86_64-cross-aarch64"
    native_dir = base / "i686" if build.target == "i686" else alarm
    # The plugins' settings: aliases, packages to preinstall, what a target needs (.NET: the selectors)
    if (build.dotnet_bin or build.nuget_bin) and not plugins.is_enabled(checkout, "dotnet"):
        raise BuildError("--dotnet-bin and --nuget-bin need the dotnet plugin (pkgkiln.toml)")
    enabled = plugins.enabled(checkout)
    for plugin in enabled:
        plugin.prepare_build(checkout, build)

    build.targets = list(planned) if planned is not None else roots(checkout, names)
    # Providers by pacman's rules (docs/design/library.md, Build groups and providers); the plugins'
    # aliases (--dotnet-bin) come first
    for name, folder in provider_aliases(checkout, build.targets, build.system).items():
        build.alias.setdefault(name, folder)
    graph = edges(checkout, build.alias)
    if build.dependants and planned is None:
        added = dependants(build.targets, graph)
        if added:
            print(f">>> With what depends on them: {', '.join(added)}", file=sys.stderr)
        build.targets += added
    packages = list(planned) if planned is not None else order(checkout, build.targets, graph)
    if not packages:
        raise BuildError("Nothing to build")
    if cross and (unprepared := [p for p in packages if not cross_ready(checkout.root / p)]):
        raise BuildError(
            "--target aarch64 cross-builds only PKGBUILDs that build for aarch64 themselves ($CARCH, "
            f"$ROOTFS_DIR), unlike these: {', '.join(unprepared)}. Their aarch64 packages would have "
            "x86_64 programs: build them natively under QEMU with --target aarch64-native instead"
        )
    for plugin in enabled:
        plugin.check_build(checkout, build, packages, carch)
    # The dependencies the system's aurutils repository has in their current version come from there
    # (--system-repo), by default for its own packages (--add, sync)
    if build.system_repo and (build.method == "local" or build.target):
        raise BuildError("--system-repo needs a chroot build for x86_64")
    if build.stage:
        build.keep = True
        build.system_repo = True if build.system_repo is None else build.system_repo
    if build.system_repo is None:
        build.system_repo = build.add
    if build.system_repo:
        repository = system or SystemRepo.find()
        build.system = (repository.name, repository.root)

    # The private repository: each build resolves the packages built before it from there
    makepkg_conf = MAKEPKG_CONF
    repo = Path("<repo>")
    temporary = False
    if build.method == "chroot" and build.dry_run:
        repo = Path(build.reuse) if build.reuse else Path("<repo>")
    elif build.method == "chroot":
        if build.target == "i686":
            archlinux32_root(native_dir)
        elif native or cross:
            alarm_root(alarm)
        staged = system_side.staging(build.system[0]) if build.stage and build.system else None
        if staged is not None and (staged / "pacman.conf").is_file():
            # Prepared builds stay there until published, and a run continues with them
            build.reuse = str(staged)
        if build.reuse:
            repo = (checkout.cwd / build.reuse).resolve()
            build.keep = True
            if not (repo / "pacman.conf").is_file():
                raise BuildError(f"{repo} isn't a repository of ./pkgkiln-dev build --keep")
            if staged is not None:
                # The system may have changed its repositories (testing) since the last run
                conf_text = devtools_pacman_conf(devtools_conf, repo, build.system)
                (repo / "pacman.conf").write_text(conf_text)
            refresh_databases(repo)
        else:
            if staged is not None:
                staged.mkdir(parents=True, exist_ok=True)
                repo = staged
            else:
                repo = Path(tempfile.mkdtemp(prefix="aur-build.", dir=builds_dir()))
            temporary = not build.keep
            # Readable by pacman's download user in the chroot (DownloadUser = alpm)
            repo.chmod(0o755)
            if build.target == "i686":
                conf_text = archlinux32_pacman_conf(native_dir, (REPO_NAME, repo))
            elif native:
                conf_text = alarm_pacman_conf(alarm, (REPO_NAME, repo))
            else:
                conf_text = devtools_pacman_conf(devtools_conf, repo, build.system)
            (repo / "pacman.conf").write_text(conf_text)
            empty_database(repo, REPO_NAME)
    status = 1
    try:
        status = build_packages(checkout, build, packages, graph, repo, makepkg_conf, system,
                                chroot_dir, multilib_dir, alarm, cross_dir, multilib_conf, native, cross,
                                native_dir, carch)  # fmt: skip
        return status
    except BuildError:
        # What was built and nothing that failed depends on goes into the system's repository already
        if system is not None and build.add and not build.dry_run:
            add_built(checkout, repo, packages, system, build, makepkg_conf)
        raise
    finally:
        # A failed build keeps what it built, to continue where it stopped
        if temporary and status and package_files(repo):
            print(
                f"Kept the repository of the packages built so far, {repo}: continue where the build "
                f"stopped with --repo {repo}",
                file=sys.stderr,
            )
        elif temporary:
            shutil.rmtree(repo, ignore_errors=True)


def build_packages(
    checkout: Checkout, build: Build, packages: list[str], graph: set[tuple[str, str]], repo: Path,
    makepkg_conf: Path, system: SystemRepo | None, chroot_dir: Path, multilib_dir: Path,
    alarm: Path, cross_dir: Path, multilib_conf: str, native: bool, cross: bool,
    native_dir: Path, carch: str,
) -> int:  # fmt: skip
    root, dry = checkout.root, build.dry_run
    conf = repo / "pacman.conf"
    chroot_args: list[str] = []
    # A native build runs everything in the root of the target's port: Arch Linux ARM under QEMU,
    # Arch Linux 32 as it is
    if native:
        chroot_dir = native_dir
        makepkg_conf = repo / f"makepkg-{carch}.conf"
        if not dry and carch == "aarch64":
            makepkg_conf.write_text(alarm_makepkg_conf(alarm))
        elif not dry:
            makepkg_conf.write_text(
                archlinux32_makepkg_conf((native_dir / "root" / "etc" / "makepkg.conf").read_text())
            )
        chroot_args += ["--makepkg-conf", str(makepkg_conf)]
    chroot_args += ["--directory", str(chroot_dir)]
    # Test builds with the sanitisers take their flags from a makepkg.conf of their own
    sanitise_args: list[str] = []
    build_makepkg = makepkg_conf
    if build.sanitise:
        sanitise_conf = repo / "makepkg-sanitise.conf"
        sanitise_args = ["--makepkg-conf", str(sanitise_conf)]
        build_makepkg = sanitise_conf
        if not dry:
            sanitise_conf.write_text(sanitise_makepkg_conf(makepkg_conf, build.sanitise))
        chroot_args += sanitise_args
    # The containers the packages build in (chroot.Chroot: devtools, without aur build)
    main_chroot = chroot.Chroot(chroot_dir, conf, build_makepkg)
    multilib_chroot = chroot.Chroot(
        multilib_dir, repo / "pacman-multilib.conf", build_makepkg, ("base-devel", "multilib-devel")
    )
    # A cross build builds everything for x86_64, those for aarch64 as well afterwards, in a container
    # of their own with the cross toolchain and the Arch Linux ARM root, into a repository of their own
    cross_repo, cross_conf, cross_makepkg = (
        repo / "aarch64",
        repo / "pacman-cross-aarch64.conf",
        repo / "makepkg-cross-aarch64.conf",
    )
    cross_chroot = chroot.Chroot(
        cross_dir, cross_conf, cross_makepkg,
        ("base-devel", "clang", "lld", "aarch64-linux-gnu-binutils", "rust-aarch64-gnu"), (alarm / "root",),
    )  # fmt: skip
    if cross and not dry:
        cross_repo.mkdir(exist_ok=True)
        cross_repo.chmod(0o755)
        if not (cross_repo / f"{CROSS_NAME}.db.tar.gz").exists():
            empty_database(cross_repo, CROSS_NAME)
        cross_conf.write_text(
            conf.read_text() + f"\n[{CROSS_NAME}]\nSigLevel = Never\nServer = file://{cross_repo}\n"
        )
        cross_makepkg.write_text(cross_makepkg_conf(alarm))

    # Dependencies only the AUR has, built by aurutils into the private repository first (with their
    # own AUR dependencies): e.g. lasso for sogo, or Microsoft's .NET of a -bin selector. Names that
    # aren't packages in the AUR are provides of the ones built, e.g. dotnet-runtime-11.0.
    if build.method == "chroot":
        aur_deps = aur_only_deps(checkout, DEVTOOLS / "pacman.conf.d" / multilib_conf, packages)
        versioned = constraints(checkout, packages)
        provided: dict[str, str] = {}
        aur_names = pkgkiln({name: versioned.get(name, set()) for name in aur_deps}, provided=provided)
        ignored = ["--ignore", ",".join(sorted(provided))] if provided else []
        if not dry:
            # Verified with the keyring of aur sync -K, which aur build passes to makepkg in the chroot
            home = keys.keyring()
            os.environ["AUR_MAKEPKG_GNUPGHOME"] = str(home)
            keys.prepare([root / p for p in packages] + keys.aur_queue(aur_names), home, build.fetch_keys)
        for name in aur_names:
            command = ["aur", "sync", "--chroot", "--no-sync", "--database", REPO_NAME, "--root", str(repo),
                       "--pacman-conf", str(conf), *chroot_args, *ignored, "--no-view", "--noconfirm", name]  # fmt: skip
            if dry and build.system and package_files(build.system[1], name):
                print(f"# {name}: in {build.system[0]} already", file=sys.stderr)
            elif dry:
                print(" ".join(command))
            elif package_files(repo, name):
                print(f">>> {name} is in {repo} already", file=sys.stderr)
            elif build.system and package_files(build.system[1], name):
                print(f">>> {name} is in {build.system[0]} already", file=sys.stderr)
            elif system_side.running_as_build_user():
                # aur sync builds unreviewed; for a repository that belongs to root, sync reviews it
                raise BuildError(f"{name} is only in the AUR: pkgkiln sync {name} builds it, with its review")
            else:
                print(f">>> Building {name} (aur sync)", file=sys.stderr)
                # 22: the dependencies have a cycle, which checkdepends can make (python-celery's on
                # python-pytest-celery, which depends on it): built without check(), as aur sync suggests
                code = subprocess.run(command, check=False).returncode
                if code == 22:
                    print(
                        f">>> {name}: its dependencies have a cycle, building them without check()",
                        file=sys.stderr,
                    )
                    run([*command, "--no-check"])
                elif code:
                    raise BuildError(f"pkgkiln: {name}: aur sync failed with exit code {code}", code)
        for name in aur_deps:
            if name in aur_names:
                continue
            if dry:
                print(f"# {name}: provided by the AUR packages above", file=sys.stderr)
            elif not repo_provides(repo, name) and not (
                build.system and repo_provides(build.system[1], name)
            ):
                raise BuildError(
                    f"pkgkiln: {name} is neither in the repositories, nor a package of this repository or the AUR, nor provided by one"
                )
    if build.method == "local" and not dry:
        # makepkg with the builder's own configuration and keyring, only checked
        keys.prepare([root / p for p in packages], None, fetch=False)
    # The packages of this repository built so far, or taken from the system's repository, by the
    # names of their packages
    built: set[str] = set()
    # What goes into a repository of the system carries on past a package that fails, with everything
    # that doesn't need it; a build for its own sake stops there
    carry_on = build.method == "chroot" and (build.add or build.stage)
    outcome = Outcome()
    unbuilt: dict[str, set[str]] = {}

    for package in packages:
        folder = root / package
        arches = architectures(folder)
        if native and not builds_for(folder, carch):
            print(f">>> Skipping {package}, it isn't for {carch}", file=sys.stderr)
            continue
        preinstalled: list[str] = []
        container: chroot.Chroot | None = None
        if build.method == "chroot":
            container = main_chroot
            # A package against multilib builds in a multilib container, with the same repository
            if not native and multilib(checkout, package, graph):
                container = multilib_chroot
                if not dry and not container.pacman_conf.exists():
                    container.pacman_conf.write_text(devtools_pacman_conf(multilib_conf, repo, build.system))
            # The packages to preinstall that are built by now
            for name in build.preinstall:
                if name not in built:
                    continue
                if dry:
                    preinstalled.append(f"{repo}/{name}-<version>.pkg.tar<compression>")
                else:
                    found = package_files(repo, name)
                    if not found and build.system:
                        found = package_files(build.system[1], name)
                    preinstalled += [str(file) for file in found]
            command = container.build_command(preinstalled)
        else:
            command = [
                "makepkg",
                "--force",
                "--cleanbuild",
                "--nodeps",
                *(["--install"] if build.install else []),
            ]
        in_system = (
            build.system is not None
            and package not in build.targets
            and built_already(folder, build.system[1], makepkg_conf)
        )
        if in_system and build.system:
            print(f">>> {package} is in {build.system[0]} already", file=sys.stderr)
        elif dry:
            print(f"(cd {package} && {chroot.shown(command)})")
        elif build.reuse and built_already(folder, repo, makepkg_conf):
            print(f">>> {package} is in {repo} already", file=sys.stderr)
        elif needed := needs_unbuilt(folder, unbuilt):
            print(
                f">>> Skipping {package}, it needs {Path(needed).name}, which wasn't built", file=sys.stderr
            )
            outcome.skipped[folder.name] = Path(needed).name
            unbuilt[package] = package_names(folder)
            continue
        else:
            print(f">>> Building {package}", file=sys.stderr)
            try:
                fetch_sources(folder)
                with pkgbuild_kept(folder):
                    if container is not None:
                        built_files = container.build(
                            folder, preinstalled, os.environ.get("AUR_MAKEPKG_GNUPGHOME")
                        )
                        chroot.add(repo, REPO_NAME, built_files)
                    else:
                        run(command, cwd=folder)
            except (BuildError, subprocess.CalledProcessError) as error:
                # A container that can't be created or updated fails every package
                if not carry_on or (container is not None and container.failed):
                    raise
                reason = str(error) if isinstance(error, BuildError) else f"exit code {error.returncode}"
                print(f">>> {package} failed ({reason}), carrying on without it", file=sys.stderr)
                outcome.failed.append(folder.name)
                unbuilt[package] = package_names(folder)
                continue
        # By the names of its packages, which the packages to preinstall are looked up by
        built.update(Srcinfo.load(folder).packages)

        if cross and "aarch64" in arches:
            command = cross_chroot.build_command(preinstalled)
            if dry:
                print(f"(cd {package} && {chroot.shown(command)})")
            elif build.reuse and built_already(folder, cross_repo, cross_makepkg):
                print(f">>> {package} for aarch64 is in {cross_repo} already", file=sys.stderr)
            else:
                print(f">>> Building {package} for aarch64", file=sys.stderr)
                fetch_sources(folder)
                with pkgbuild_kept(folder):
                    built_files = cross_chroot.build(
                        folder, preinstalled, os.environ.get("AUR_MAKEPKG_GNUPGHOME")
                    )
                chroot.add(cross_repo, CROSS_NAME, built_files)
                check_cross_built(folder, cross_repo)

    if unbuilt:
        from pkgkiln.unneeded import read_database  # here: unneeded imports this module

        entries = read_database(repo / f"{REPO_NAME}.db.tar.gz")
        outcome.held = sorted(held_back(entries, {p: build_needs(root / p) for p in unbuilt}))
        outcome.report()
        if build.stage:
            outcome.save(repo)
    if system is not None:
        if dry:
            print(
                f"# then add the packages of {repo} to the system's aurutils repository"
                + (", signed" if build.signing else "")
                + (", removing the files they replace" if build.remove else ""),
                file=sys.stderr,
            )
        else:
            # Once all have been built or failed; add_built does it for a build that was stopped
            if files := without_held(package_files(repo), outcome):
                system.add(files, bool(build.signing), build.remove)
    if build.method == "chroot" and build.keep and not dry:
        print(f"Repository kept at {repo}", file=sys.stderr)
        if build.sanitise:
            print(
                f"Its packages are test builds with -fsanitize={build.sanitise}, not to be installed as the usual ones",
                file=sys.stderr,
            )
        if cross:
            print(f"The aarch64 packages are in {cross_repo}", file=sys.stderr)
    return 1 if unbuilt else 0


def newer(version: str, than: str) -> bool:
    """Whether a version is newer than another, by pacman's comparison."""
    return (
        int(subprocess.run(["vercmp", version, than], capture_output=True, text=True, check=True).stdout) > 0
    )


def misplaced(
    checkout: Checkout,
    arch: Callable[[str], tuple[str, str] | None] = overrides.arch_version,
    aur: Callable[[list[str]], dict[str, dict[str, Any]]] = maintainers.aur_info,
) -> list[str]:
    """Our packages of overrides/ and local/ that wouldn't do what they're there for.

    An override replaces Arch Linux's package (the version pacman would install), so it has to be
    newer, and belongs in local/ once Arch has dropped the package. A package of local/ replaces the
    AUR's of the same name, if there is one, so it has to be newer than that; it belongs in overrides/
    once Arch Linux has the package. Each note says what to do.
    """
    found = []
    folders = {f: Srcinfo.load(checkout.root / f) for f in checkout.package_dirs() if kind(f) != AUR}
    on_aur = aur([name for srcinfo in folders.values() for name in srcinfo.pkgnames()]) if folders else {}
    for folder, srcinfo in folders.items():
        ours, theirs = srcinfo.version(), arch(srcinfo.pkgbase)
        in_aur = on_aur.get(srcinfo.pkgbase)
        if kind(folder) == OVERRIDES:
            if theirs is None:
                where = "the AUR has it" if in_aur else "nor does the AUR"
                found.append(
                    f"{folder}: Arch Linux doesn't have it anymore, {where}: move it to local/, or drop it"
                )
            elif not newer(ours, theirs[0]):
                found.append(
                    f"{folder} {ours} doesn't replace Arch Linux's {theirs[0]} ({theirs[1]}): "
                    "give it a newer version, or remove it (overrides remove)"
                )
        elif theirs is not None:
            found.append(
                f"{folder}: Arch Linux has it now ({theirs[0]}, {theirs[1]}): move it to overrides/, "
                "or drop it"
            )
        elif in_aur and not newer(ours, str(in_aur["Version"])):
            found.append(
                f"{folder} {ours} doesn't replace the AUR's {in_aur['Version']}: "
                "give it a newer version, or drop it"
            )
    return found


# The suffixes of VCS packages, as aur vercmp-devel's: their version comes from pkgver() at the build,
# so the repository's is newer than the AUR's as a rule, and a rebuild is what updates them
VCS_SUFFIXES = ("-git", "-hg", "-svn", "-bzr", "-darcs", "-fossil", "-cvs")
