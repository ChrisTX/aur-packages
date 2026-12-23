"""pacman.conf's part of pkgkiln's repositories: one Include line for each, and the file of ours it
includes, /etc/pacman.d/pkgkiln-NAME.conf, with the repository's section.

So pkgkiln changes its own file and leaves pacman.conf alone but for that line. Its place is what
counts, as an Include is read as if the file stood there: above every other repository, as pacman
takes a package from the first one that has it, and directly above one, never above settings of
[options], which would become the included section's.
"""

from __future__ import annotations

import os
import re
import shutil
import urllib.parse
from pathlib import Path

from pkgkiln.build import BuildError

PACMAN_CONF = Path("/etc/pacman.conf")
INCLUDES = Path("/etc/pacman.d")


def include_file(name: str) -> Path:
    """The file with a repository's section."""
    return INCLUDES / f"pkgkiln-{name}.conf"


def section(name: str, server: str, siglevel: str = "Required") -> str:
    return f"[{name}]\nSigLevel = {siglevel}\nServer = {server}\n"


def local_section(name: str, folder: Path) -> str:
    """The section of a repository on this host. TrustedOnly is pacman's default, said for clarity."""
    return section(name, f"file://{urllib.parse.quote(str(folder))}", "Required TrustedOnly")


def headers(conf: str) -> list[tuple[int, str]]:
    """The sections pacman.conf has itself, each with its line."""
    lines = enumerate(conf.splitlines())
    return [(index, match[1]) for index, line in lines if (match := re.match(r"\s*\[(.+?)\]", line))]


def first_repository(conf: str) -> str:
    """The repository whose section is the first of pacman.conf's own, above which ours belong."""
    return next((header for _, header in headers(conf) if header != "options"), "")


def include_line(path: Path) -> re.Pattern[str]:
    return re.compile(rf"(?m)^([ \t]*Include[ \t]*=[ \t]*){re.escape(str(path))}[ \t]*$")


def with_include(conf: str, name: str) -> str:
    """A pacman.conf that includes a repository's file, before all others and above the comment of the
    one that was first; as it is if it does already, wherever that is."""
    if include_line(include_file(name)).search(conf):
        return conf
    sections = headers(conf)
    if name in (header for _, header in sections):
        raise BuildError(f"{PACMAN_CONF} has a section [{name}] of its own already: remove it first")
    lines = conf.splitlines(keepends=True)
    first = next((index for index, header in sections if header != "options"), len(lines))
    while first and lines[first - 1].startswith("#"):
        first -= 1
    before = "".join(lines[:first])
    before += "" if not before or before.endswith("\n") else "\n"
    return f"{before}Include = {include_file(name)}\n\n{''.join(lines[first:])}"


def renamed(text: str, old: str, new: str, folder: Path | None, where: Path) -> str:
    """A configuration with a repository's section renamed, and its file:// server in the new folder."""
    parts = re.split(r"(?m)^(?=[ \t]*\[)", text)
    header = re.compile(rf"[ \t]*\[{re.escape(old)}\]")
    found = [index for index, part in enumerate(parts) if header.match(part)]
    if len(found) != 1:
        raise BuildError(f"{where} doesn't have one section [{old}] of its own, but {len(found)}")
    changed = header.sub(f"[{new}]", parts[found[0]], count=1)
    if folder is not None:
        server = re.compile(r"(?m)^([ \t]*Server[ \t]*=[ \t]*)file://.*$")
        url = f"file://{urllib.parse.quote(str(folder))}"
        changed, servers = server.subn(lambda match: f"{match[1]}{url}", changed)
        if servers != 1:
            raise BuildError(f"The section [{old}] of {where} doesn't have one file:// server")
    parts[found[0]] = changed
    return "".join(parts)


def included_server(name: str) -> str:
    """The server of the repository our file includes under a name, empty without one."""
    path = include_file(name)
    found = re.search(r"(?m)^[ \t]*Server[ \t]*=[ \t]*(\S+)", path.read_text()) if path.is_file() else None
    return found[1].rstrip("/") if found else ""


def plan_rename(old: str, new: str, folder: Path | None) -> dict[Path, str | None]:
    """The files a repository's new name or folder changes, each with its new text, None for one that
    goes: its included file and the line for it, or the section pacman.conf has itself."""
    conf = PACMAN_CONF.resolve()
    text, included = conf.read_text(), include_file(old)
    line = include_line(included)
    if not line.search(text) or not included.is_file():
        return {conf: renamed(text, old, new, folder, PACMAN_CONF)}
    changed: dict[Path, str | None] = {
        include_file(new): renamed(included.read_text(), old, new, folder, included)
    }
    if new != old:
        if include_file(new).exists():
            raise BuildError(f"There is {include_file(new)} already")
        changed[conf] = line.sub(lambda match: f"{match[1]}{include_file(new)}", text)
        changed[included] = None
    return changed


def write(files: dict[Path, str | None]) -> None:
    """Write files as root, in order, each replaced in one step with its permissions kept."""
    for path, text in files.items():
        if text is None:
            path.unlink(missing_ok=True)
            continue
        temporary = path.with_name(f".{path.name}.pkgkiln")
        temporary.write_text(text)
        if path.exists():
            shutil.copystat(path, temporary)
        else:
            temporary.chmod(0o644)
        os.replace(temporary, path)
