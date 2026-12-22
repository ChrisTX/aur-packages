"""The upstream issues, pull requests and commits the packages refer to, on GitHub, and on GitLab
instances by their URL.

For each one in the comments of a package's PKGBUILD: its state, and for a merged pull request or a
commit whether the upstream version the package builds contains it, so that its backport can go, or
else which release does. Contained means in the package's own repository at the tag or commit of
its source, or in a git submodule of that repository from the other one (SourcePawn in SourceMod).
"""

import json as jsonlib
import re
import sys
import threading
import urllib.parse
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any

from pkgkiln.repo import OVERRIDES, Checkout, kind
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.web import request, request_json

API = "https://api.github.com/repos"
# The references looked up at once: each one's requests follow each other, the references don't.
# GitHub allows 100 concurrent requests, and 5000 an hour with a token.
WORKERS = 16
# The newest releases of a repository looked through for the one that has a merged fix: the releases
# of several lines alternate (SourceMod's 1.12 and 1.13), so the newest needn't be of the line with it
RELEASES = 10
NAME = r"[A-Za-z0-9_.-]+"
# https://github.com/owner/repo/pull/1 or /issues/1, owner/repo#1, a bare #1 (the package's own
# repository), and commits as owner/repo@0e3f7dbc
URL = re.compile(rf"https://github\.com/({NAME}/{NAME})/(?:pull|issues)/([0-9]+)")
SHORT = re.compile(rf"(?<![\w./-])({NAME}/{NAME})#([0-9]+)\b")
BARE = re.compile(r"(?<![\w/#])#([0-9]+)\b")
COMMIT = re.compile(rf"(?<![\w./-])({NAME}/{NAME})@([0-9a-f]{{7,40}})\b")
# https://gitlab.example.org/group/repo/-/merge_requests/1, /-/issues/1 or /-/commit/0e3f7dbc
GITLAB_URL = re.compile(
    rf"https://(gitlab\.[A-Za-z0-9.-]+)/({NAME}(?:/{NAME})+)/-/(?:(merge_requests|issues)/([0-9]+)|commit/([0-9a-f]{{7,40}}))"
)
# A source on GitLab: a git checkout, or an archive or release of a tag
GITLAB_SOURCE = re.compile(
    rf"https://(gitlab\.[A-Za-z0-9.-]+)/({NAME}(?:/{NAME})+?)"
    r"(?:(?:\.git)?(?:\?signed)?#(?:tag|commit)=([^?]+)|/-/(?:archive|releases)/([^/]+)/)"
)
# The tag, commit or branch of a source on GitHub: a git checkout or an archive
SOURCE_REF = re.compile(r"#(?:tag|commit|branch)=([^?]+)|/archive/(?:refs/tags/)?(.+?)\.(?:tar\.gz|zip)$")


@dataclass(frozen=True)
class Reference:
    repository: str
    number: int | None = None
    commit: str | None = None
    # A GitLab instance, GitHub if empty; merge requests and issues have numbers of their own there
    host: str = ""
    merge_request: bool = False

    def __str__(self) -> str:
        return (
            f"{self.repository}{'!' if self.merge_request else '#'}{self.number}"
            if self.number is not None
            else f"{self.repository}@{self.commit}"
        )


def sources(srcinfo: Srcinfo) -> dict[str, str]:
    """The package's sources on GitHub, in their order: owner/repository and its tag or commit,
    empty for a branch's head."""
    found: dict[str, str] = {}
    for entry in srcinfo.base.get("source", []):
        url = entry.split("::", 1)[-1]
        if match := re.search(rf"github\.com/({NAME})/({NAME}?)(\.git)?([/#?]|$)", url):
            ref = SOURCE_REF.search(url)
            found.setdefault(
                f"{match[1]}/{match[2]}", next((g for g in ref.groups() if g), "") if ref else ""
            )
    return found


def gitlab_sources(srcinfo: Srcinfo) -> dict[str, str]:
    """The package's sources on GitLab: host/group/repository and its tag or commit."""
    found: dict[str, str] = {}
    for entry in srcinfo.base.get("source", []):
        if match := GITLAB_SOURCE.search(entry.split("::", 1)[-1]):
            found.setdefault(f"{match[1]}/{match[2].removesuffix('.git')}", match[3] or match[4])
    return found


def source(srcinfo: Srcinfo) -> tuple[str, str]:
    """owner/repository and the tag or commit of the package's first source on GitHub, empty if none."""
    return next(iter(sources(srcinfo).items()), ("", ""))


def text_references(text: str, own: str) -> list[Reference]:
    """The references in a text, in their order."""
    found: list[Reference] = []
    for match in GITLAB_URL.finditer(text):
        number = int(match[4]) if match[4] else None
        found.append(Reference(match[2], number, match[5], match[1], match[3] == "merge_requests"))
    text = URL.sub(lambda m: f"{m[1]}#{m[2]}", GITLAB_URL.sub("", text))
    for match in SHORT.finditer(text):
        found.append(Reference(match[1], number=int(match[2])))
    if own:
        for match in BARE.finditer(SHORT.sub("", text)):
            found.append(Reference(own, number=int(match[1])))
    for match in COMMIT.finditer(text):
        found.append(Reference(match[1], commit=match[2]))
    return found


def references(pkgbuild: str, own: str) -> list[Reference]:
    """The references in the comments of a PKGBUILD, each once, in their order."""
    found: list[Reference] = []
    for line in pkgbuild.splitlines():
        comment = line.split("#", 1)[1] if line.lstrip().startswith("#") else ""
        if not comment and " # " in line:
            comment = line.split(" # ", 1)[1]
        found += text_references(comment, own)
    return list(dict.fromkeys(found))


# What a change the package carries is to upstream, in a comment right above it:
#   # upstream: backport owner/repo#1     a fix of upstream's, until the packaged version has it
#   # upstream: pending owner/repo#1      our own proposal, the same
#   # upstream: workaround owner/repo#1   for an upstream issue, until it's closed
#   # upstream: none <why>                ours only, e.g. Arch's system libraries
VERBS = ("backport", "pending", "workaround", "none")
DIRECTIVE = re.compile(r"^\s*#\s*upstream:\s*(.*)$")
MISSING = (
    "a patch without '# upstream: backport|pending|workaround REFERENCE' or "
    "'# upstream: none REASON' in the comment right above it"
)
# The lines that apply a patch file, which need a directive
PATCH_LINE = re.compile(r"^\s*(?:patch\b|git(?:\s+-C\s+\S+)*\s+(?:apply|am)\b)")


@dataclass(frozen=True)
class Directive:
    line: int
    verb: str
    references: tuple[Reference, ...]
    text: str


def directive(number: int, text: str, own: str) -> tuple[Directive | None, str]:
    """A directive's line parsed, or what's wrong with it."""
    # The verb, then the references or the reason, e.g. after a comma
    match = re.match(r"(\S*?)[,:]?(?:\s+|$)(.*)", text.strip())
    verb, rest = (match[1], match[2].strip()) if match else ("", "")
    if verb not in VERBS:
        return None, f"upstream: {verb or '(nothing)'}: the verb is one of {', '.join(VERBS)}"
    found = tuple(dict.fromkeys(text_references(rest, own)))
    if verb == "none":
        if not rest:
            return None, "upstream: none needs the reason, e.g. 'upstream: none, system libraries'"
        return Directive(number, verb, (), rest), ""
    if not found:
        return None, f"upstream: {verb} needs a reference: owner/repo#1, its URL or owner/repo@commit"
    return Directive(number, verb, found, rest), ""


def directives(pkgbuild: str, own: str) -> tuple[list[Directive], list[tuple[int, str]]]:
    """The directives of a PKGBUILD, and its problems as (line, message): a malformed directive, and
    a patch file applied without a directive in the comment right above it."""
    found: list[Directive] = []
    problems: list[tuple[int, str]] = []
    above = False  # whether the comment block right above has a directive
    for number, line in enumerate(pkgbuild.splitlines(), 1):
        if line.lstrip().startswith("#"):
            if match := DIRECTIVE.match(line):
                above = True
                parsed, problem = directive(number, match[1], own)
                if parsed is not None:
                    found.append(parsed)
                else:
                    problems.append((number, problem))
            continue
        if PATCH_LINE.match(line) and not above:
            problems.append((number, MISSING))
        above = False
    return found, problems


# For the daily check (notes): the answers that can't change anymore, kept across checks, and the
# requests that failed in this one
persistent: dict[str, Any] | None = None
failed: list[str] = []
# Guards both, and the answers of once, for the lookups in parallel (states)
lock = threading.Lock()
# The answers of the functions of once, which forget clears
caches: list[dict[Any, Any]] = []


def once[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """functools.cache for the lookups in parallel: a call already running is waited for rather than
    made again, so each URL is asked for once. forget clears them all."""
    answers: dict[Any, Future[R]] = {}
    caches.append(answers)

    @wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        key = (args, tuple(sorted(kwargs.items())))
        with lock:
            future = answers.get(key)
            mine = future is None
            if future is None:
                future = answers[key] = Future()
        if not mine:
            return future.result()
        try:
            future.set_result(function(*args, **kwargs))
        except BaseException as error:  # noqa: BLE001 (passed on to the waiting threads, and raised)
            future.set_exception(error)
        return future.result()

    return wrapper


def forget() -> None:
    with lock:
        for answers in caches:
            answers.clear()


def final(url: str, data: Any) -> dict[str, Any] | None:
    """What of an answer of GitHub's API can't change anymore, to keep; None if it can.

    Whether a number is an issue or a pull request, a closed pull request (merged or not), that a
    tag or commit contains a commit (the packaged versions are tags or commits), and a commit's date.
    """
    if not isinstance(data, dict):
        return None
    if "/api/v4/" in url:
        # A merged merge request of GitLab's; a closed one can be opened again
        keys = ("state", "sha", "merge_commit_sha", "squash_commit_sha")
        return {key: data.get(key) for key in keys} if data.get("state") == "merged" else None
    if re.search(r"/issues/[0-9]+$", url):
        return {"pull_request": data["pull_request"]} if "pull_request" in data else {}
    if re.search(r"/pulls/[0-9]+$", url) and data.get("state") == "closed":
        return {key: data.get(key) for key in ("state", "merged", "merge_commit_sha", "draft")}
    if re.search(r"/commits/[0-9a-f]{7,40}$", url):
        return {"commit": {"committer": {"date": committed(data)}}}
    if "/compare/" in url and data.get("status") in ("ahead", "identical"):
        return {"status": data["status"]}
    return None


@once
def json(url: str) -> Any:
    with lock:
        if persistent is not None and url in persistent:
            return persistent[url]
    data = request_json(url)
    with lock:
        if data is None:
            failed.append(url)
        elif persistent is not None and (kept := final(url, data)) is not None:
            persistent[url] = kept
    return data


def contains(repository: str, commit: str, ref: str) -> bool | None:
    """Whether a ref of a repository contains a commit, None if GitHub can't tell."""
    comparison = json(f"{API}/{repository}/compare/{commit}...{ref}")
    if not isinstance(comparison, dict):
        return None
    return comparison.get("status") in ("ahead", "identical")


@once
def submodule(repository: str, ref: str, other: str) -> str:
    """The commit a repository's git submodule of another repository has at a ref, empty if none."""
    gitmodules = request(f"https://raw.githubusercontent.com/{repository}/{ref}/.gitmodules")
    for section in (gitmodules or b"").decode(errors="replace").split("[submodule")[1:]:
        path = re.search(r"^\s*path\s*=\s*(\S+)", section, re.MULTILINE)
        url = re.search(r"^\s*url\s*=\s*(\S+)", section, re.MULTILINE)
        if (
            path
            and url
            and re.search(rf"github\.com[/:]{re.escape(other)}(\.git)?/?$", url[1], re.IGNORECASE)
        ):
            contents = json(f"{API}/{repository}/contents/{path[1]}?ref={ref}")
            if isinstance(contents, dict) and contents.get("type") == "submodule":
                return str(contents.get("sha", ""))
    return ""


@once
def releases(repository: str) -> tuple[tuple[str, str], ...]:
    """A repository's newest releases, prereleases included, newest first: their tags and when they
    were published. Else its newest tags, without a time."""
    found = json(f"{API}/{repository}/releases?per_page={RELEASES}")
    if isinstance(found, list) and found:
        return tuple(
            (str(release["tag_name"]), str(release.get("published_at") or ""))
            for release in found
            if release.get("tag_name")
        )
    tags = json(f"{API}/{repository}/tags?per_page={RELEASES}")
    return tuple((str(tag["name"]), "") for tag in tags if tag.get("name")) if isinstance(tags, list) else ()


def committed(data: Any) -> str:
    """When a commit of GitHub's API was committed, empty if it doesn't say."""
    try:
        return str(data["commit"]["committer"]["date"] or "")
    except KeyError, TypeError:
        return ""


def first_release(repository: str, since: str, has: Callable[[str], bool | None]) -> str:
    """The newest of a repository's newest releases that has something, empty if none.

    Only the releases published since a commit was (since, a time of GitHub's API) can have it.
    """
    for tag, published in releases(repository):
        if since and published and published < since:
            break
        if has(tag):
            return tag
    return ""


def short(version: str) -> str:
    return version[:12] if re.fullmatch(r"[0-9a-f]{40}", version) else version


def released(
    reference: Reference, commit: str, own: str, version: str, others: dict[str, str] | None = None
) -> tuple[str, bool]:
    """Where a merged commit is released: in the packaged version, or the newest release that has it.

    The packaged version of the reference's repository: the package's own (its first source), another
    of its sources (others, owner/repository and its tag or commit), or a git submodule of its own.
    Another source pinned at a commit is where it's released instead, see pinned_release.
    """
    pinned = {name.lower(): ref for name, ref in (others or {}).items()}.get(reference.repository.lower())
    if pinned and reference.repository.lower() != own.lower():
        if PINNED.fullmatch(pinned):
            return pinned_release(reference, commit, pinned)
        own, version = reference.repository, pinned
    shown = short(version)
    if own and version:
        if reference.repository.lower() == own.lower():
            packaged: str | None = version
        else:
            packaged = submodule(own, version, reference.repository) or None
        if packaged is not None:
            inside = contains(reference.repository, commit, packaged)
            if inside:
                return f"in the packaged {shown}", True
            if inside is False and reference.repository.lower() != own.lower():
                # The submodule of another release of the package
                def has(tag: str) -> bool | None:
                    if tag == version:
                        return False
                    theirs = submodule(own, tag, reference.repository)
                    return bool(theirs) and contains(reference.repository, commit, theirs)

                newer = first_release(own, since(reference.repository, commit), has)
                return f"not in the packaged {shown}" + (f", in {newer}" if newer else ""), False
    newest = first_release(
        reference.repository,
        since(reference.repository, commit),
        lambda tag: contains(reference.repository, commit, tag),
    )
    if newest:
        prefix = (
            f"not in the packaged {shown}, " if reference.repository.lower() == (own or "").lower() else ""
        )
        return f"{prefix}in {newest}", False
    return "not released yet", False


# A source's commit rather than a tag
PINNED = re.compile(r"[0-9a-f]{7,40}")


def pinned_release(reference: Reference, commit: str, pinned: str) -> tuple[str, bool]:
    """Where a commit is, for another source pinned at a commit: whether the pin has it, and the
    release that has it. A pin past a release is a backport itself, of what it's pinned for, so what
    we carry can go once a release has it, back to a release."""
    inside = contains(reference.repository, commit, pinned)
    newest = first_release(
        reference.repository,
        since(reference.repository, commit),
        lambda tag: contains(reference.repository, commit, tag),
    )
    where = f"in {newest}" if newest else "not released yet"
    if inside:
        return f"in the pinned {short(pinned)}, {where}", bool(newest)
    return f"not in the pinned {short(pinned)}, {where}", False


def since(repository: str, commit: str) -> str:
    """When a commit was committed, which no release published before can have; empty if unknown."""
    return committed(json(f"{API}/{repository}/commits/{commit}"))


def newest_tag(tags: Iterable[str]) -> str:
    """The newest of a repository's tags by the numbers in their names, without prereleases (rc)."""
    versions = [tag for tag in tags if re.fullmatch(r"\D*[0-9]+(?:[._-][0-9]+)*", tag)]
    return max(versions, key=lambda tag: [int(part) for part in re.findall(r"[0-9]+", tag)], default="")


def gitlab_state(reference: Reference, version: str) -> tuple[str, bool]:
    """state of a reference on GitLab, whose API is public for public repositories: version is the
    tag or commit the package builds of its repository, empty if it isn't one of its sources."""
    project = f"https://{reference.host}/api/v4/projects/{urllib.parse.quote(reference.repository, safe='')}"
    commit, kind = reference.commit, "commit"
    if commit is None:
        kind = "merge_requests" if reference.merge_request else "issues"
        found = json(f"{project}/{kind}/{reference.number}")
        if not isinstance(found, dict) or "state" not in found:
            return "not found", False
        opened = found["state"] in ("opened", "locked")
        if not reference.merge_request:
            return f"issue {'open' if opened else found['state']}", False
        if opened:
            return "open (draft)" if found.get("draft") else "open", False
        if found["state"] != "merged":
            return "closed, not merged", False
        # A merge without a merge commit (fast-forward) has the branch's
        commit, kind = (
            found.get("merge_commit_sha") or found.get("squash_commit_sha") or found["sha"],
            "merged",
        )
    refs = json(f"{project}/repository/commits/{commit}/refs?type=tag&per_page=100")
    if not isinstance(refs, list):
        return f"{kind}, not found in the repository", False
    tags = [str(ref["name"]) for ref in refs]
    if version and version in tags:
        return f"{kind}, in the packaged {version}", True
    prefix = f"not in the packaged {short(version)}, " if version else ""
    newest = newest_tag(tags)
    return f"{kind}, " + (f"{prefix}in {newest}" if newest else "not released yet"), False


def state(
    reference: Reference, own: str, version: str, others: dict[str, str] | None = None
) -> tuple[str, bool]:
    """A reference's state, and whether the packaged version contains its fix."""
    if reference.host:
        return gitlab_state(reference, (others or {}).get(f"{reference.host}/{reference.repository}", ""))
    if reference.commit is not None:
        where, packaged = released(reference, reference.commit, own, version, others)
        return f"commit, {where}", packaged
    issue = json(f"{API}/{reference.repository}/issues/{reference.number}")
    if not isinstance(issue, dict):
        return "not found", False
    if "pull_request" not in issue:
        reason = f" ({issue['state_reason'].replace('_', ' ')})" if issue.get("state_reason") else ""
        return f"issue {issue.get('state', '?')}{reason}", False
    pull = json(f"{API}/{reference.repository}/pulls/{reference.number}")
    if not isinstance(pull, dict):
        return "not found", False
    if pull.get("merged"):
        where, packaged = released(reference, str(pull.get("merge_commit_sha")), own, version, others)
        return f"merged, {where}", packaged
    if pull.get("state") == "closed":
        return "closed, not merged", False
    return "open (draft)" if pull.get("draft") else "open", False


Lookup = tuple[Reference, str, str, dict[str, str]]


def states(lookups: Iterable[Lookup]) -> list[tuple[str, bool]]:
    """The states of references (state's arguments), looked up in parallel, in their order."""
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return list(pool.map(lambda lookup: state(*lookup), lookups))


def note(text: str, packaged: bool) -> str | None:
    """What a directive's reference in this state wants done, if anything."""
    if packaged:
        return f"{text}: check whether what we carry for it can go"
    if text == "closed, not merged":
        return "closed without being merged: check what we carry for it"
    if text.startswith("issue closed"):
        return f"{text}: check whether what we carry for it can go"
    return None


def url(reference: Reference) -> str:
    if reference.host:
        page = (
            f"commit/{reference.commit}"
            if reference.number is None
            else f"{'merge_requests' if reference.merge_request else 'issues'}/{reference.number}"
        )
        return f"https://{reference.host}/{reference.repository}/-/{page}"
    if reference.number is None:
        return f"https://github.com/{reference.repository}/commit/{reference.commit}"
    return f"https://github.com/{reference.repository}/issues/{reference.number}"


def package_directives(checkout: Checkout, name: str) -> tuple[list[Directive], str, str, dict[str, str]]:
    """A package's directives, its own repository on GitHub and version, and its sources there and
    on GitLab."""
    srcinfo = Srcinfo.load(checkout.root / name)
    found = sources(srcinfo)
    own, version = next(iter(found.items()), ("", ""))
    found |= gitlab_sources(srcinfo)
    parsed, _ = directives((checkout.root / name / "PKGBUILD").read_text(), own)
    return parsed, own, version, found


def notes(checkout: Checkout, cache_file: Path) -> list[dict[str, str]] | None:
    """What wants something done, for the daily check, from the # upstream: directives: a reference
    the packaged version contains (a merged pull request or a commit), a pull request closed without
    being merged, a closed issue. None if a request failed, e.g. at GitHub's rate limit, so the notes
    of the last check stay.

    Asks only about what can still change: the answers that can't are kept in cache_file.
    """
    global persistent
    try:
        loaded = jsonlib.loads(cache_file.read_text()) if cache_file.exists() else {}
    except jsonlib.JSONDecodeError:
        loaded = {}
    persistent = loaded if isinstance(loaded, dict) else {}
    failed.clear()
    forget()
    found = []
    try:
        wanted: list[tuple[str, str, Reference]] = []
        lookups: list[Lookup] = []
        for name in checkout.package_dirs():
            parsed, own, version, others = package_directives(checkout, name)
            for entry in parsed:
                for reference in entry.references:
                    wanted.append((name, entry.verb, reference))
                    lookups.append((reference, own, version, others))
        for (name, verb, reference), result in zip(wanted, states(lookups), strict=True):
            if message := note(*result):
                found.append(
                    {"folder": name, "reference": str(reference), "url": url(reference),
                     "message": f"{verb}: {message}"}
                )  # fmt: skip
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(jsonlib.dumps(persistent, indent=1, sort_keys=True) + "\n")
    finally:
        persistent = None
        forget()
    return None if failed else found


def mentions(pkgbuild: str, own: str) -> dict[Reference, str]:
    """The verbs of the references the comments only mention, in their prose rather than in a
    directive: the verb of the directive of their comment block, "" without one."""
    found: dict[Reference, str] = {}
    block: list[Reference] = []
    verb = ""

    def close() -> None:
        for reference in block:
            found.setdefault(reference, verb)
        block.clear()

    for line in pkgbuild.splitlines():
        if line.lstrip().startswith("#"):
            if match := DIRECTIVE.match(line):
                verb = match[1].split(None, 1)[0].rstrip(",:") if match[1].strip() else ""
            else:
                block.extend(text_references(line.split("#", 1)[1], own))
            continue
        close()
        verb = ""
        if " # " in line:
            block.extend(text_references(line.split(" # ", 1)[1], own))
            close()
    close()
    return found


def run_check(checkout: Checkout, paths: Sequence[str]) -> int:
    """That every patch a PKGBUILD applies has a well-formed directive right above it (the hook)."""
    status = 0
    names = [path.removesuffix("/PKGBUILD") for path in paths]
    for name in checkout.select(list(dict.fromkeys(names))):
        if kind(name) == OVERRIDES:
            continue
        own = source(Srcinfo.load(checkout.root / name))[0]
        _, problems = directives((checkout.root / name / "PKGBUILD").read_text(), own)
        for number, problem in problems:
            print(f"{name}/PKGBUILD:{number}: {problem}", file=sys.stderr)
            status = 1
    return status


def run_upstream(checkout: Checkout, packages: Sequence[str], check: bool = False) -> int:
    """Show the upstream references of the packages, with the verb of their directive, and what the
    directives' references want done; with check, only check the directives, offline. A reference
    the comments only mention has the verb of its comment's directive in parentheses, as context
    that wants nothing done, and "-" in a comment without one."""
    if check:
        return run_check(checkout, packages)
    wanted = []
    rows: list[tuple[str, Reference, str]] = []
    lookups: list[Lookup] = []
    for name in checkout.select(packages):
        parsed, own, version, others = package_directives(checkout, name)
        pkgbuild = (checkout.root / name / "PKGBUILD").read_text()
        verbs = {reference: entry.verb for entry in parsed for reference in entry.references}
        mentioned = mentions(pkgbuild, own)
        for reference in references(pkgbuild, own):
            if reference in verbs:
                verb = verbs[reference]
            elif mentioned.get(reference):
                verb = f"({mentioned[reference]})"
            else:
                verb = "-"
            rows.append((name, reference, verb))
            lookups.append((reference, own, version, others))
    for (name, reference, verb), (text, packaged) in zip(rows, states(lookups), strict=True):
        print(f"{name:<38} {reference!s:<44} {verb:<12} {text}")
        if verb in VERBS and (message := note(text, packaged)):
            wanted.append(f"{name}: {reference} ({verb}): {message}")
    if wanted:
        sys.stdout.flush()
        print("\nWhat the upstream: directives want done:", file=sys.stderr)
        for entry in wanted:
            print(f"  {entry}", file=sys.stderr)
    return 0
