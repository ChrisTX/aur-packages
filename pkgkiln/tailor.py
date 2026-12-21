"""Each package's copy of the template, tailored to it (sync-templates): only the hooks and the typos
entries its files need, so a package names only the tools of its own languages, and a change of the
template reaches only the packages it concerns (docs/design/library.md, The registry's layout).

The template (templates/package) stays the full catalogue, and so does the top level's
configuration. A hook stays when a file of the package matches its files, exclude and types, as
pre-commit decides it, by identify's tags; a guard (language: fail, like no-downloads, which catches
files that shouldn't be there) always stays. A typos entry stays when its name occurs in a file typos
checks; a pattern of extend-ignore-re when it matches one. Comments belong to the entries below them.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The template's own files: a package's copies of them would name every hook and word
TEMPLATE_FILES = (".editorconfig", ".pre-commit-config.yaml", ".typos.toml")
HOOK_INDENT = "      "


@dataclass
class File:
    """A file of a package: its path relative to the package, its identify tags, its text."""

    path: str
    tags: set[str]
    text: str


def listed(folder: Path) -> list[str]:
    """The files of a package folder, tracked or new, without the ignored ones, relative to it."""
    output = subprocess.run(
        ["git", "-C", str(folder), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [path for path in output.split("\0") if path]


def package_files(folder: Path, paths: Sequence[str]) -> list[File]:
    """The package's files (paths relative to it), without the template's copies."""
    # Here, not at the top: only pkgkiln-dev's templates need identify, pkgkiln runs without it
    from identify import identify

    found = []
    for path in paths:
        full = folder / path
        if path in TEMPLATE_FILES or not full.is_file() or full.is_symlink():
            continue
        tags = set(identify.tags_from_path(str(full)))
        text = full.read_text(errors="replace") if "text" in tags else ""
        found.append(File(path, tags, text))
    return found


def hook_wanted(hook: dict[str, Any], files: Sequence[File]) -> bool:
    """Whether a hook would run on a file of the package (pre-commit's filters), or is a guard."""
    if hook.get("language") == "fail" or hook.get("always_run"):
        return True
    include = re.compile(hook.get("files", ""))
    exclude = re.compile(hook.get("exclude", "^$"))
    types = set(hook.get("types", ["file"]))
    types_or = set(hook.get("types_or", []))
    exclude_types = set(hook.get("exclude_types", []))
    return any(
        include.search(file.path)
        and not exclude.search(file.path)
        and types <= file.tags
        and (not types_or or file.tags & types_or)
        and not file.tags & exclude_types
        for file in files
    )


def hooks(template: str, files: Sequence[File]) -> str:
    """The template's hooks file with the hooks the package needs, comments and spacing as they are."""
    import yaml  # as identify, only for pkgkiln-dev's templates

    lines = template.splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == "hooks:") + 1
    head, body = lines[:start], lines[start:]
    # Chunks: the comments above a hook, the hook, and the blank lines before them
    chunks: list[tuple[list[str], list[str], int]] = []
    comments: list[str] = []
    blanks = 0
    current: list[str] | None = None
    for line in body:
        if line.startswith(f"{HOOK_INDENT}- id:"):
            current = [line]
            chunks.append((comments, current, blanks))
            comments, blanks = [], 0
        elif line.startswith(f"{HOOK_INDENT}#") or (not line.strip() and current is None):
            if line.strip():
                comments.append(line)
            else:
                blanks += 1
        elif not line.strip():
            current = None
            blanks += 1
        elif current is not None:
            current.append(line)
    out = list(head)
    for chunk_comments, hook_lines, before in chunks:
        hook = yaml.safe_load("\n".join(line[len(HOOK_INDENT) :] for line in hook_lines))[0]
        if not hook_wanted(hook, files):
            continue
        if before and len(out) > len(head):
            out.append("")
        out += chunk_comments + hook_lines
    return "\n".join(out) + "\n"


def excluded(path: str, patterns: Sequence[str]) -> bool:
    """Whether typos leaves a file out, by the patterns of its [files] extend-exclude."""
    for pattern in patterns:
        bare = pattern.removeprefix("**/")
        if pattern.endswith("/"):
            if path.startswith(bare) or f"/{bare}" in f"/{path}":
                return True
        elif fnmatch.fnmatch(Path(path).name, pattern) or fnmatch.fnmatch(path, pattern):
            return True
    return False


def typos(template: str, files: Sequence[File], also: Sequence[str] = ()) -> str:
    """The template's typos settings with the entries whose names occur in the files typos checks,
    the package's own tailored copies of the template (also) included."""
    excludes = tomllib.loads(template).get("files", {}).get("extend-exclude", [])
    text = "\n".join([*(file.text for file in files if not excluded(file.path, excludes)), *also])
    lowered = text.lower()
    filtered = ("default.extend-identifiers", "default.extend-words")
    out: list[str] = []
    section = ""
    in_ignore = False
    # A section's header waits for its first entry; comments belong to the group of entries below
    # them, up to the next comment, and wait for the group's first entry that stays
    header: list[str] = []
    comments: list[str] = []
    after_entry = False

    def comment(line: str) -> None:
        nonlocal comments, after_entry
        if after_entry:
            comments, after_entry = [], False
        comments.append(line)

    def entry(line: str, keep: bool) -> None:
        nonlocal header, comments, after_entry
        after_entry = True
        if keep:
            out.extend(header + comments + [line])
            header, comments = [], []

    for line in template.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]") and not in_ignore:
            section, comments, after_entry = stripped.strip("[]"), [], False
            header = [line] if section in filtered else []
            if section not in filtered:
                out.append(line)
            continue
        if section == "default" and stripped.startswith("extend-ignore-re"):
            in_ignore, comments, after_entry = True, [], False
            out.append(line)
        elif in_ignore:
            if stripped == "]":
                in_ignore = False
                out.append(line)
            elif stripped.startswith("#"):
                comment(line)
            elif stripped:
                entry(line, bool(re.search(tomllib.loads(f"p = {stripped.rstrip(',')}")["p"], text)))
        elif section in filtered:
            if stripped.startswith("#"):
                comment(line)
            elif "=" in stripped:
                name = stripped.split("=", 1)[0].strip()
                identifier = section == "default.extend-identifiers"
                entry(line, name in text if identifier else name.lower() in lowered)
            elif not stripped and not header:
                out.append(line)
        else:
            out.append(line)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"
