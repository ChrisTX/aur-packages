"""What the unattended preparation does about packages that fail to build."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pkgkiln import build, failures, overrides, resolve, sync, syncdb, vcs
from pkgkiln import status as status_module
from pkgkiln import system as system_side
from pkgkiln.registries import Candidate, LocalRegistry, Registries
from pkgkiln.repo import Checkout
from pkgkiln.repostate import RepoState
from pkgkiln.review import Approval

START = datetime(2026, 12, 1, tzinfo=UTC)


def test_waits_longer_each_time() -> None:
    known: dict[str, failures.Failure] = {}
    waits = []
    for _ in range(5):
        known = failures.after(known, {"a": "1"}, ["a"], START)
        waits.append((known["a"].again - START).days)
    assert waits == [1, 2, 4, 7, 7]
    assert set(failures.waiting(known, {"a": "1"}, START + timedelta(days=6))) == {"a"}
    # Due again, or something new about it
    assert failures.waiting(known, {"a": "1"}, START + timedelta(days=7)) == {}
    assert failures.waiting(known, {"a": "2"}, START) == {}
    assert failures.after(known, {"a": "2"}, ["a"], START)["a"].times == 1
    # Built; another that wasn't tried stays
    known["b"] = failures.Failure("1", 1, START.isoformat())
    assert set(failures.after(known, {"a": "1"}, [], START)) == {"b"}


def test_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(system_side, "STAGING", tmp_path)
    assert failures.load("aur") == {}
    known = {"a": failures.Failure("1", 1, START.isoformat())}
    failures.save("aur", known)
    assert failures.load("aur") == known
    failures.file("aur").write_text('{"a": {"other": 1}}')
    assert failures.load("aur") == {}
    failures.save("aur", {})
    assert not failures.file("aur").exists()


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    """A checkout with bad, needs-bad, which needs it, and good."""
    root = tmp_path / "checkout"
    for name, extra in (("bad", ""), ("needs-bad", "\tdepends = bad\n"), ("good", "")):
        folder = root / "packages" / "local" / name
        folder.mkdir(parents=True)
        (folder / "PKGBUILD").write_text("pkgver=1\n")
        (folder / ".SRCINFO").write_text(
            f"pkgbase = {name}\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n{extra}\npkgname = {name}\n"
        )
    commit(root, "init", "-q")
    return Checkout(root, root)


def commit(root: Path, *first: str) -> None:
    git = ["git", "-C", str(root), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"]
    for command in ([*git, *first] if first else None, [*git, "add", "."], [*git, "commit", "-qm", "x"]):
        if command:
            subprocess.run(command, check=True)


def test_the_preparation_leaves_a_failure_for_later(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    staging = tmp_path / "staging"
    (staging / "aur").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(system_side, "STAGING", staging)
    monkeypatch.setattr(system_side, "system_repository", lambda name: True)
    monkeypatch.setattr(system_side, "running_as_build_user", lambda: True)
    monkeypatch.setattr(system_side, "registry_clone", lambda name, remote: checkout.root)
    repository = build.SystemRepo("aur", tmp_path, tmp_path / "aur.db.tar.zst")
    monkeypatch.setattr(build.SystemRepo, "find", classmethod(lambda cls, name=None: repository))
    monkeypatch.setattr(build, "misplaced", lambda checkout: [])
    monkeypatch.setattr(sync, "read_database", lambda database: {})
    monkeypatch.setattr(overrides, "repositories", list)
    monkeypatch.setattr(sync, "outdated_builds", lambda *arguments: [])
    monkeypatch.setattr(syncdb, "refresh", lambda: tmp_path)
    monkeypatch.setattr(resolve, "system_satisfier", lambda databases: lambda names: set())
    monkeypatch.setattr(
        Registries, "default", classmethod(lambda cls, c: Registries([LocalRegistry("ours", c)]))
    )
    # The packages planned, whatever the resolver needs
    names = ["bad", "needs-bad", "good"]

    def planned(*arguments: object, **options: object) -> sync.SyncPlan:
        found = LocalRegistry("ours", checkout).lookup(names)
        return sync.SyncPlan(list(names), dict.fromkeys(names, "new"), dict(found))

    monkeypatch.setattr(sync, "plan", planned)
    now = [START]
    monkeypatch.setattr(failures, "now", lambda: now[0])
    built: list[list[str]] = []
    broken = {"bad"}

    def run_build(checkout: Checkout, names: object, settings: object, planned: list[str]) -> int:
        folders = [Path(folder).name for folder in planned]
        built.append(folders)
        failed = sorted(broken & set(folders))
        if not failed:
            return 0
        build.Outcome(failed, {"needs-bad": "bad"}).save(staging / "aur")
        return 1

    monkeypatch.setattr(build, "run_build", run_build)

    def prepare() -> tuple[int, list[str]]:
        built.clear()
        status = sync.run_sync(checkout, [], build.Build(), rebuilds=False, prepare=True)
        return status, built[0] if built else []

    def summary() -> dict[str, dict[str, object]]:
        found: dict[str, dict[str, object]] = json.loads(system_side.summary_file("aur").read_text())
        return found

    assert prepare() == (1, names)
    assert summary()["failed"] and summary()["failures"]["bad"] == {
        "times": 1,
        "again": "2026-12-02T00:00:00+00:00",
    }
    # Six hours later: only the others, but it's still named
    now[0] += timedelta(hours=6)
    capsys.readouterr()
    assert prepare() == (0, ["good"])
    assert "bad: failed 1 time as it is, tried again after 2026-12-02 00:00 UTC" in capsys.readouterr().err
    assert not summary()["failed"] and list(summary()["failures"]) == ["bad"]
    assert status_module.failing(summary())[0].startswith("bad: failed 1 time, tried again after ")
    # Changed: at once, and the count starts again
    (checkout.root / "packages" / "local" / "bad" / "PKGBUILD").write_text("pkgver=1 # fixed?\n")
    commit(checkout.root)
    assert prepare() == (1, names) and failures.load("aur")["bad"].times == 1
    # A day later, as it is
    now[0] += timedelta(days=1)
    assert prepare() == (1, names) and failures.load("aur")["bad"].times == 2
    # Built at last
    now[0] += timedelta(days=2)
    broken.clear()
    assert prepare() == (0, names) and failures.load("aur") == {} and summary()["failures"] == {}


def test_build_key_of_the_aurs() -> None:
    candidate = Candidate("a", "a", "1-1", "aur")
    key = sync.build_key(candidate, Approval("c0"), "new")
    assert key == sync.build_key(candidate, Approval("c0"), "new")
    others = {
        sync.build_key(candidate, Approval("c1"), "new"),
        sync.build_key(candidate, Approval("c0", "an edit"), "new"),
        sync.build_key(candidate, Approval("c0"), "new commits (abc)"),
    }
    assert len(others) == 3 and key not in others


def test_new_commits(checkout: Checkout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tests.test_sync import entries

    for name in ("tool-git", "same-git"):
        folder = checkout.root / "packages" / "local" / name
        folder.mkdir()
        (folder / "PKGBUILD").touch()
        (folder / ".SRCINFO").write_text(
            f"pkgbase = {name}\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n"
            f"\tsource = git+https://example.org/{name}.git\n\npkgname = {name}\n"
        )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    state = RepoState.load("test-commits")
    state.vcs = {n: {f"https://example.org/{n}.git": "a" * 40} for n in ("tool-git", "same-git")}
    state.save()
    remote = {"https://example.org/tool-git.git": "b" * 40, "https://example.org/same-git.git": "a" * 40}
    real = vcs.moved
    monkeypatch.setattr(vcs, "moved", lambda p, recorded: real(p, recorded, lambda s: remote[s.url]))
    # One of the AUR's without a clone here is left out
    repo = entries(**{"tool-git": "1-1", "same-git": "1-1", "gone-git": "1-1", "good": "1-1"})
    assert status_module.new_commits(checkout, "test-commits", repo) == {"tool-git": "b" * 12}
