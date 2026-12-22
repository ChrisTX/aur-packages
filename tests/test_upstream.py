"""The upstream references of the packages, read offline."""

import pytest

from pkgkiln import upstream
from pkgkiln.srcinfo import Srcinfo
from pkgkiln.upstream import Reference

PKGBUILD = """\
source=("git+https://github.com/owner/project.git#tag=1.0")
prepare() {
  # Backported (https://github.com/owner/project/pull/12, merged as owner/project@0e3f7dbc), see
  # also other/lib#7 and our issue #34: fixed upstream in other/lib@abcdef1; PR #12 again
  sed -i 's/#99//' file  # #56 of the package
  echo "${var#1}"
}
"""


def test_references() -> None:
    assert upstream.references(PKGBUILD, "owner/project") == [
        Reference("owner/project", number=12),
        Reference("owner/project", commit="0e3f7dbc"),
        Reference("other/lib", number=7),
        Reference("owner/project", number=34),
        Reference("other/lib", commit="abcdef1"),
        Reference("owner/project", number=56),
    ]
    # Without a repository of its own, bare numbers mean nothing
    assert Reference("owner/project", number=34) not in upstream.references(PKGBUILD, "")


def test_source() -> None:
    def parse(source: str) -> tuple[str, str]:
        return upstream.source(Srcinfo.parse(f"pkgbase = x\n\tsource = {source}\n"))

    assert parse("git+https://github.com/a/b.git#tag=1.13.0.7493") == ("a/b", "1.13.0.7493")
    assert parse("git+https://github.com/a/b.git#tag=2.1.10?signed") == ("a/b", "2.1.10")
    assert parse("b-1.tar.gz::https://github.com/a/b/archive/refs/tags/v7.6.10.tar.gz") == ("a/b", "v7.6.10")
    assert parse("b.tar.gz::https://github.com/a/b/archive/0123abc.tar.gz") == ("a/b", "0123abc")
    assert parse("https://example.org/b-1.tar.gz") == ("", "")


def test_final_keeps_what_cant_change() -> None:
    api = "https://api.github.com/repos/o/r"
    # An issue stays an issue, a pull request a pull request
    assert upstream.final(f"{api}/issues/1", {"state": "open", "body": "text"}) == {}
    assert upstream.final(f"{api}/issues/2", {"pull_request": {"url": "x"}}) == {"pull_request": {"url": "x"}}
    # Closed pull requests, merged or not, but not open ones
    merged = {"state": "closed", "merged": True, "merge_commit_sha": "abc", "draft": False, "title": "t"}
    assert upstream.final(f"{api}/pulls/2", merged) == {
        "state": "closed",
        "merged": True,
        "merge_commit_sha": "abc",
        "draft": False,
    }
    assert upstream.final(f"{api}/pulls/3", {"state": "open"}) is None
    # A tag or commit that contains a commit, but not one that doesn't (yet: it could be a branch)
    assert upstream.final(f"{api}/compare/abc...v1", {"status": "ahead", "files": []}) == {"status": "ahead"}
    assert upstream.final(f"{api}/compare/abc...v1", {"status": "behind"}) is None
    assert upstream.final(f"{api}/releases?per_page=1", [{"tag_name": "v1"}]) is None


DIRECTIVES = """\
prepare() {
  # A fix of upstream's
  # upstream: backport owner/project#12
  patch -Np1 -i "$srcdir/fix.patch"
  # upstream: pending #13 and other/lib@abcdef1
  patch -Np1 -d lib -i "$srcdir/lib.patch"
  # upstream: none, the system's zlib
  git -C sub apply "$srcdir/zlib.patch"
  # Not a directive above it
  patch -Np1 -i "$srcdir/bare.patch"
  # upstream: workaround
  # upstream: none
  # upstream: fixed owner/project#1
  patch -Np1 -i "$srcdir/broken.patch"

  # upstream: backport owner/project#14
  sed -i 's/a/b/' file
  # upstream: backport owner/project#15
  cd sub || exit
  patch -Np1 -i "$srcdir/far.patch"
}
"""


def test_directives() -> None:
    found, problems = upstream.directives(DIRECTIVES, "owner/project")
    assert [(d.line, d.verb, d.references) for d in found] == [
        (3, "backport", (Reference("owner/project", number=12),)),
        (5, "pending", (Reference("owner/project", number=13), Reference("other/lib", commit="abcdef1"))),
        (7, "none", ()),
        (16, "backport", (Reference("owner/project", number=14),)),
        (18, "backport", (Reference("owner/project", number=15),)),
    ]
    assert found[2].text == "the system's zlib"
    # The patch without a directive, the malformed ones, and a directive that isn't right above
    assert [line for line, _ in problems] == [10, 11, 12, 13, 20]
    assert "verb is one of" in problems[3][1]


MENTIONS = """\
makedepends=(lib)  # since owner/lib#3
prepare() {
  # Reverts owner/project@0e3f7dbc, which turned it off
  # upstream: none, ours only
  patch -Np1 -i "$srcdir/revert.patch"
  # Merged as owner/project@abcdef1, see also other/lib#7
  # upstream: pending owner/project#12
  patch -Np1 -i "$srcdir/fix.patch"
  # Unrelated to other/lib#7 here
  sed -i 's/a/b/' file
}
"""


def test_mentions() -> None:
    # The verb of the directive of their comment, the first comment's for a reference in several,
    # none for a comment without a directive; not the directives' own references
    assert upstream.mentions(MENTIONS, "owner/project") == {
        Reference("owner/lib", number=3): "",
        Reference("owner/project", commit="0e3f7dbc"): "none",
        Reference("owner/project", commit="abcdef1"): "pending",
        Reference("other/lib", number=7): "pending",
    }


def test_note() -> None:
    assert upstream.note("merged, in the packaged 1.0", True)
    assert upstream.note("commit, in the packaged 1.0", True)
    assert upstream.note("closed, not merged", False)
    assert upstream.note("issue closed (completed)", False)
    assert upstream.note("merged, not in the packaged 1.0, in 1.1", False) is None
    assert upstream.note("open", False) is None
    assert upstream.note("issue open", False) is None


def test_released_in_another_source(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = []

    def contains(repository: str, commit: str, ref: str) -> bool:
        asked.append((repository, commit, ref))
        return True

    monkeypatch.setattr(upstream, "contains", contains)
    reference = Reference("other/lib", number=7)
    others = {"owner/project": "1.0", "Other/Lib": "v2.0"}
    # Its own source of the other repository, rather than a submodule of the package's
    assert upstream.released(reference, "abc", "owner/project", "1.0", others) == (
        "in the packaged v2.0",
        True,
    )
    assert asked == [("other/lib", "abc", "v2.0")]


# SourceMod's releases of two lines, newest first, as the releases of GitHub's API list them
SOURCEMOD_RELEASES = (
    ("1.12.0.7264", "2026-12-03T10:00:00Z"),
    ("1.13.0.7498", "2026-12-02T10:00:00Z"),
    ("1.13.0.7496", "2026-11-24T10:00:00Z"),
    ("1.12.0.7263", "2026-11-24T09:00:00Z"),
)


def released_with(
    monkeypatch: pytest.MonkeyPatch, committed: str, has: set[str], submodules: dict[str, str] | None = None
) -> list[str]:
    """released's lookups stubbed: SourceMod's releases, a commit of the time committed, which the
    refs of has contain, and submodules (tag: commit). The refs it asked about."""
    asked: list[str] = []

    def contains(repository: str, commit: str, ref: str) -> bool:
        asked.append(ref)
        return ref in has

    monkeypatch.setattr(upstream, "releases", lambda repository: SOURCEMOD_RELEASES)
    monkeypatch.setattr(upstream, "since", lambda repository, commit: committed)
    monkeypatch.setattr(upstream, "contains", contains)
    monkeypatch.setattr(upstream, "submodule", lambda own, tag, other: (submodules or {}).get(tag, ""))
    return asked


def test_released_in_another_line(monkeypatch: pytest.MonkeyPatch) -> None:
    # Merged for 1.13: the newest release is 1.12's, which doesn't have it
    asked = released_with(monkeypatch, "2026-11-08T00:00:00Z", {"1.13.0.7496", "1.13.0.7498"})
    reference = Reference("alliedmodders/sourcemod", number=2607)
    assert upstream.released(reference, "abc", "alliedmodders/sourcemod", "1.12.0.7264") == (
        "not in the packaged 1.12.0.7264, in 1.13.0.7498",
        False,
    )
    assert asked == ["1.12.0.7264", "1.12.0.7264", "1.13.0.7498"]


def test_released_not_before_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Committed after two of the releases: those can't have it, and aren't asked about
    asked = released_with(monkeypatch, "2026-11-30T00:00:00Z", set())
    reference = Reference("zyantific/zydis", number=661)
    assert upstream.released(reference, "abc", "", "") == ("not released yet", False)
    assert asked == ["1.12.0.7264", "1.13.0.7498"]


def test_released_in_a_submodule_of_another_line(monkeypatch: pytest.MonkeyPatch) -> None:
    # SourcePawn's fix in the submodule of 1.13.0.7498 only, not of the packaged 1.12.0.7264
    submodules = {"1.12.0.7264": "sp112", "1.13.0.7498": "sp113new", "1.13.0.7496": "sp113old"}
    asked = released_with(monkeypatch, "2026-11-08T00:00:00Z", {"sp113new"}, submodules)
    reference = Reference("alliedmodders/sourcepawn", number=1214)
    assert upstream.released(reference, "abc", "alliedmodders/sourcemod", "1.12.0.7264") == (
        "not in the packaged 1.12.0.7264, in 1.13.0.7498",
        False,
    )
    # The packaged version's submodule once, not again as a release
    assert asked == ["sp112", "sp113new"]


def test_final_keeps_a_commits_date() -> None:
    commit = {"sha": "0" * 40, "commit": {"committer": {"date": "2026-11-08T00:00:00Z"}}, "files": []}
    assert upstream.final(f"{upstream.API}/owner/repo/commits/{'0' * 40}", commit) == {
        "commit": {"committer": {"date": "2026-11-08T00:00:00Z"}}
    }
    assert upstream.committed(upstream.final(f"{upstream.API}/owner/repo/commits/0e3f7dbc", commit)) == (
        "2026-11-08T00:00:00Z"
    )
    assert upstream.committed({}) == ""


def test_sources() -> None:
    srcinfo = Srcinfo.parse(
        "pkgbase = x\n"
        "\tsource = git+https://github.com/a/b.git#tag=1.0\n"
        "\tsource = git+https://github.com/c/d.git#commit=0123abc\n"
        "\tsource = git+https://github.com/e/f.git\n"
    )
    assert upstream.sources(srcinfo) == {"a/b": "1.0", "c/d": "0123abc", "e/f": ""}


def test_once_asks_once_in_parallel() -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor

    calls = []

    @upstream.once
    def lookup(url: str) -> str:
        calls.append(url)
        time.sleep(0.05)
        return url.upper()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lookup, ["a"] * 8 + ["b"]))
    assert results == ["A"] * 8 + ["B"]
    assert sorted(calls) == ["a", "b"]
    upstream.forget()
    assert lookup("a") == "A"
    assert calls.count("a") == 2


def test_once_passes_errors_on() -> None:
    @upstream.once
    def broken(url: str) -> str:
        raise ValueError(url)

    with pytest.raises(ValueError, match="x"):
        broken("x")
    # The failure is kept like an answer, until forget
    with pytest.raises(ValueError, match="x"):
        broken("x")
    upstream.forget()


def test_released_in_a_pinned_source(monkeypatch: pytest.MonkeyPatch) -> None:
    # Test::Nginx pinned at a commit of its master for its fix: what counts is a release that has it
    pin = "ee25abdaa38f8506309aafb8a1949aec92873488"
    others = {"ledgetech/lua-resty-http": "v0.18.0", "openresty/test-nginx": pin}
    reference = Reference("openresty/test-nginx", commit="58cf0d5")
    released_with(monkeypatch, "2026-11-08T00:00:00Z", {pin})
    assert upstream.released(reference, "58cf0d5", "ledgetech/lua-resty-http", "v0.18.0", others) == (
        "in the pinned ee25abdaa38f, not released yet",
        False,
    )
    released_with(monkeypatch, "2026-11-08T00:00:00Z", {pin, "1.13.0.7498"})
    assert upstream.released(reference, "58cf0d5", "ledgetech/lua-resty-http", "v0.18.0", others) == (
        "in the pinned ee25abdaa38f, in 1.13.0.7498",
        True,
    )
    released_with(monkeypatch, "2026-11-08T00:00:00Z", {"1.13.0.7498"})
    assert upstream.released(reference, "58cf0d5", "ledgetech/lua-resty-http", "v0.18.0", others) == (
        "not in the pinned ee25abdaa38f, in 1.13.0.7498",
        False,
    )


def test_gitlab(monkeypatch: pytest.MonkeyPatch) -> None:
    page = "https://gitlab.archlinux.org/archlinux/devtools/-"
    text = f"pending {page}/merge_requests/354 and {page}/issues/279, {page}/commit/0e3f7dbc; o/r#1"
    request, issue, commit, github = upstream.text_references(text, "own/repo")
    assert [str(r) for r in (request, issue, commit, github)] == [
        "archlinux/devtools!354",
        "archlinux/devtools#279",
        "archlinux/devtools@0e3f7dbc",
        "o/r#1",
    ]
    assert upstream.url(request) == f"{page}/merge_requests/354"
    assert upstream.url(issue) == f"{page}/issues/279" and upstream.url(commit) == f"{page}/commit/0e3f7dbc"
    srcinfo = Srcinfo.parse(
        "pkgbase = x\n\tsource = https://gitlab.archlinux.org/archlinux/devtools/-/releases/v1.5.3/"
        "downloads/devtools-1.5.3.tar.gz\n\tsource = git+https://gitlab.com/a/b/c.git#tag=2.0?signed\n"
    )
    others = upstream.gitlab_sources(srcinfo)
    assert others == {"gitlab.archlinux.org/archlinux/devtools": "v1.5.3", "gitlab.com/a/b/c": "2.0"}
    api = "https://gitlab.archlinux.org/api/v4/projects/archlinux%2Fdevtools"
    merged = {"state": "merged", "sha": "abc", "merge_commit_sha": None, "squash_commit_sha": None}
    tags = [{"name": "v1.5.9"}, {"name": "v1.5.10"}, {"name": "v1.6.0rc1"}]
    answers = {f"{api}/repository/commits/abc/refs?type=tag&per_page=100": tags}
    monkeypatch.setattr(upstream, "json", answers.get)

    def state(answer: object, version: dict[str, str]) -> tuple[str, bool]:
        answers[f"{api}/merge_requests/354"] = answer  # type: ignore[assignment]
        return upstream.state(request, "own/repo", "1", version)

    assert state({"state": "opened", "draft": False}, others) == ("open", False)
    assert state({"state": "closed"}, others) == ("closed, not merged", False)
    assert state(merged, others) == ("merged, not in the packaged v1.5.3, in v1.5.10", False)
    released = {"gitlab.archlinux.org/archlinux/devtools": "v1.5.10"}
    assert state(merged, released) == ("merged, in the packaged v1.5.10", True)
    tags.clear()
    assert state(merged, others) == ("merged, not released yet", False)
    assert state(None, others) == ("not found", False)
    # Kept: what can't change any more
    assert upstream.final(f"{api}/merge_requests/354", merged) == merged
    assert upstream.final(f"{api}/merge_requests/354", {"state": "closed"}) is None
    assert upstream.final(f"{api}/issues/1", {"state": "opened"}) is None
