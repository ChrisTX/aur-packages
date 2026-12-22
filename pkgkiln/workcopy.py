"""The person's copy of a package under review: its files at the commit to review, to read and to
edit, and what an edit needs before it's built.

The AUR's clones may be the build user's, which the review only reads. So the files are written to a
private folder, whose git repository (next to them, not in them) has the trees to compare with: the
reviewed commit's and the fetched one's. An edit becomes a patch on the fetched commit, kept with the
approval in the repository's state and applied to the clone when it's built.

Checksums and .SRCINFO come from makepkg, which runs the PKGBUILD's code: as the build user where the
repository belongs to root, and only once the package has been approved.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

from pkgkiln import sources, system
from pkgkiln.reveal import readable, reveal

# The user's and the system's configuration of git left out, and the package's .gitattributes
# overridden: neither changes what is shown or patched
ENVIRONMENT = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
ATTRIBUTES = "* !diff !text !eol !crlf !filter !ident !working-tree-encoding !whitespace !binary\n"

# The package's files come in on stdin and go out on stdout, as tar: the build user can't read the
# copy, nor write to it. $1: sums to update the checksums, $2: the folder of the downloads
REGENERATE = """
set -e
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
tar -x -C "$work"
cd "$work"
if [ "$1" = sums ]; then
  SRCDEST="$2" updpkgsums >&2
fi
makepkg --printsrcinfo > .SRCINFO.new
mv .SRCINFO.new .SRCINFO
# Without the owner's name, whose lookup tar's AppArmor profile denies
tar --numeric-owner -c PKGBUILD .SRCINFO
"""


def order(name: str) -> tuple[int, str]:
    """The files in the order to read them: what runs first, what is generated or legal last."""
    if name == "PKGBUILD":
        return 0, name
    if name.endswith(".install"):
        return 1, name
    if name == ".SRCINFO":
        return 4, name
    if name.startswith((".", "LICENSE", "REUSE", "keys/")):
        return 3, name
    return 2, name


class WorkCopy:
    """The files of a package at a commit, in folder/files."""

    def __init__(self, folder: Path, clone: Path, head: str, reviewed: str | None) -> None:
        self.folder = folder
        self.clone = clone
        self.files = folder / "files"
        self.git_dir = folder / "git"
        self.files.mkdir()
        subprocess.run(
            ["git", "init", "--quiet", "--bare", str(self.git_dir)],
            env={**os.environ, **ENVIRONMENT},
            check=True,
        )
        (self.git_dir / "info").mkdir(exist_ok=True)
        (self.git_dir / "info" / "attributes").write_text(ATTRIBUTES)
        # The tree of the reviewed commit, None if there is none to compare with
        self.base = self.extract(reviewed) if reviewed else None
        self.head = self.extract(head)

    def command(self, *arguments: str) -> list[str]:
        return [
            "git",
            f"--git-dir={self.git_dir}",
            f"--work-tree={self.files}",
            "--literal-pathspecs",
            *arguments,
        ]

    def git(self, *arguments: str, input: bytes | None = None, check: bool = True) -> bytes:
        return subprocess.run(
            self.command(*arguments),
            cwd=self.files,
            env={**os.environ, **ENVIRONMENT},
            input=input,
            capture_output=True,
            check=check,
        ).stdout

    def extract(self, commit: str) -> str:
        """Write the files of a commit of the clone, instead of what's there; their tree. Not with
        git archive, from which .gitattributes can leave files out (export-ignore)."""
        shutil.rmtree(self.files)
        self.files.mkdir()

        def clone(*arguments: str) -> bytes:
            return subprocess.run(system.git(self.clone, *arguments), capture_output=True, check=True).stdout

        # Symbolic links last, so that no file is written through one
        entries = [entry for entry in clone("ls-tree", "-r", "-z", commit).split(b"\0") if entry]
        for entry in sorted(entries, key=lambda entry: entry.startswith(b"120000")):
            details, _, name = entry.partition(b"\t")
            mode, kind, sha = details.decode().split()
            path = self.files / os.fsdecode(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if kind != "blob":
                # A submodule: makepkg doesn't fetch them, its folder stays empty
                path.mkdir()
                continue
            content = clone("cat-file", "blob", sha)
            if mode == "120000":
                path.symlink_to(os.fsdecode(content))
            else:
                path.write_bytes(content)
                path.chmod(0o755 if mode == "100755" else 0o644)
        return self.tree()

    def tree(self) -> str:
        """The files as they are now, as a tree of the copy's repository."""
        self.git("add", "--all", "--force", ".")
        return self.git("write-tree").decode().strip()

    @property
    def edited(self) -> bool:
        return self.tree() != self.head

    def changed(self, since: str) -> list[str]:
        """The files changed since a tree, deleted ones included."""
        self.tree()
        listed = self.git("diff", "--name-only", "--no-renames", "-z", since).split(b"\0")
        return [os.fsdecode(name) for name in listed if name]

    def names(self, everything: bool) -> list[str]:
        """The files to show: all, or those changed since the reviewed commit, edits included."""
        if everything or not self.base:
            self.tree()
            found = [os.fsdecode(name) for name in self.git("ls-files", "-z").split(b"\0") if name]
            # An edit can delete one: still shown, as a deletion
            found += [name for name in self.changed(self.head) if name not in found]
        else:
            found = self.changed(self.base)
        return sorted(found, key=order)

    def diff(self, since: str) -> str:
        """The changes since a tree, to read."""
        self.tree()
        return reveal(
            self.git("diff", "--stat", "--patch", "--no-color", since).decode("utf-8", "backslashreplace")
        )

    def text(self, everything: bool) -> str:
        """What names() lists as one text, for a pager: the diff, or the files in full."""
        if self.base and not everything:
            return self.diff(self.base)
        return "".join(
            f"==> {reveal(name.encode(errors='surrogateescape').decode('utf-8', 'backslashreplace'))} <==\n"
            f"{self.content(name)}\n"
            for name in self.names(everything)
        )

    def content(self, name: str) -> str:
        path = self.files / name
        if path.is_symlink():
            return reveal(f"(a symbolic link to {os.readlink(path)})\n")
        return readable(path.read_bytes()) if path.is_file() else "(deleted)\n"

    def patch(self) -> str:
        """The edit, as a patch on the fetched commit; empty without one. Bytes that aren't UTF-8 are
        kept as surrogates, which JSON can store (see patch_bytes)."""
        self.tree()
        return self.git("diff", "--binary", "--no-color", "--no-renames", "--full-index", self.head).decode(
            "utf-8", "surrogateescape"
        )

    def apply(self, patch: str) -> bool:
        """Apply an earlier edit to a newer commit; whether it still applies, all of it or nothing.
        .SRCINFO is left out, as it's generated again with the approval."""
        result = subprocess.run(
            self.command("apply", "--whitespace=nowarn", "--exclude=.SRCINFO", "-"),
            cwd=self.files,
            env={**os.environ, **ENVIRONMENT},
            input=patch_bytes(patch),
            capture_output=True,
            check=False,
        )
        return result.returncode == 0

    def reset(self) -> None:
        """Drop the edit."""
        self.git("read-tree", self.head)
        shutil.rmtree(self.files)
        self.files.mkdir()
        self.git("checkout-index", "--all", "--force")

    def regenerate(self, build_user: bool) -> None:
        """Update .SRCINFO after an edit, and the checksums if it changed the sources: another
        version or URL, or a file that is one. Runs the PKGBUILD's code."""
        before = self.git("show", f"{self.head}:.SRCINFO").decode("utf-8", "replace")
        edited = set(self.changed(self.head))
        self.makepkg("srcinfo", build_user)
        after = (self.files / ".SRCINFO").read_text()
        if source_lines(before) != source_lines(after) or edited & local_sources(after):
            self.makepkg("sums", build_user)

    def makepkg(self, what: str, build_user: bool) -> None:
        """Run REGENERATE on the files, as the build user or as the person, and take PKGBUILD and
        .SRCINFO from it. Downloads go to where the build looks for them."""
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w") as archive:
            archive.add(self.files, arcname=".", filter=without_owner)
        downloads = self.clone if build_user else sources.srcdest(self.clone)
        command = ["sh", "-c", REGENERATE, "pkgkiln", what, str(downloads)]
        result = subprocess.run(
            system.as_build_user(command) if build_user else command,
            input=packed.getvalue(),
            stdout=subprocess.PIPE,
            check=True,
        )
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
            for name in ("PKGBUILD", ".SRCINFO"):
                member = archive.getmember(name)
                content = archive.extractfile(member) if member.isfile() else None
                if content is None:
                    raise RuntimeError(f"{name} isn't a file any more")
                # Replaced, not written through a symbolic link the package may have there
                (self.files / name).unlink(missing_ok=True)
                (self.files / name).write_bytes(content.read())


def without_owner(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """The person's name and IDs stay out of the archive."""
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def source_lines(srcinfo: str) -> list[str]:
    """The sources of a .SRCINFO, those of architectures included, without their checksums."""
    lines = [line.strip() for line in srcinfo.splitlines()]
    return [line for line in lines if line.partition(" = ")[0].split("_")[0] == "source"]


def local_sources(srcinfo: str) -> set[str]:
    """The sources that are files of the package."""
    return {
        line.partition(" = ")[2] for line in source_lines(srcinfo) if "://" not in line and "::" not in line
    }


def patch_bytes(patch: str) -> bytes:
    return patch.encode("utf-8", "surrogateescape")


def checkout(clone: Path, commit: str, patch: str, build_user: bool) -> None:
    """Check out an approved commit in a clone to build it, with the person's edit committed on top,
    so that the next checkout finds a clean tree."""

    def run(*arguments: str, input: bytes | None = None) -> None:
        command = system.git(
            clone,
            "-c",
            "user.name=pkgkiln",
            "-c",
            "user.email=pkgkiln@localhost",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        )
        subprocess.run(system.as_build_user(command) if build_user else command, input=input, check=True)

    run("checkout", "--quiet", "--force", "--detach", commit)
    if patch:
        run("apply", "--index", "--whitespace=nowarn", "-", input=patch_bytes(patch))
        run("commit", "--quiet", "--no-verify", "--message=Edited in the review")
