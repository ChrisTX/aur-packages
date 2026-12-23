"""The update check's state, which the tray shows, and the tray's installed files."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import tray, updates
from pkgkiln.repo import Checkout


def test_rate_limited() -> None:
    assert updates.rate_limited("API rate limit exceeded")
    assert updates.rate_limited("HTTPError(403, 'Forbidden') https://api.github.com/repos/x")
    assert not updates.rate_limited("HTTPError(404, 'Not Found') https://api.github.com/repos/x")
    assert not updates.rate_limited("HTTPError(403, 'Forbidden') https://example.org")


def test_short() -> None:
    message = "HTTPError(404, 'Not Found', HTTPResponse(effective_url='https://x/y', code=404, …)) and more"
    assert updates.short(message) == "HTTP 404 Not Found (https://x/y)"
    assert updates.short("unexpected error happened: boom\ntraceback") == "boom"


def test_merge_keeps_what_this_check_didnt_learn() -> None:
    previous = {
        "updates": [
            {"package": "kept", "current": "1", "new": "2"},
            {"package": "fixed", "current": "1", "new": "2"},
        ],
        "failures": [{"package": "kept", "message": "old"}, {"package": "fixed", "message": "old"}],
        "rate_limited": {"packages": ["waiting", "fixed"], "retry": "later"},
    }
    new = {
        "results": True,
        "updates": [{"package": "new", "current": "1", "new": "3"}],
        "failed": ["broken"],
        "failures": [{"package": "broken", "message": "HTTP 500"}],
        "rate_limited": [],
        "error": None,
    }
    # fixed and new were checked; kept and waiting weren't, broken failed
    state = updates.merge(new, previous, ["fixed", "new", "broken"], Path("/checkout"))
    assert [u["package"] for u in state["updates"]] == ["kept", "new"]
    assert [f["package"] for f in state["failures"]] == ["broken", "kept"]
    assert state["rate_limited"] == {"packages": ["waiting"], "retry": None}
    assert state["checkout"] == "/checkout"


def test_merge_without_results_keeps_everything() -> None:
    previous = {
        "updates": [{"package": "a", "current": "1", "new": "2"}],
        "rate_limited": {"packages": ["b"]},
    }
    state = updates.merge({"error": "nvchecker failed: x"}, previous, ["a", "b"], Path("/c"))
    assert state["updates"] == previous["updates"]
    assert state["rate_limited"]["packages"] == ["b"]
    assert state["error"] == "nvchecker failed: x"


def test_a_failed_check_is_tried_again_once() -> None:
    def failures(previous: dict[str, Any], error: str | None = None) -> list[tuple[str, bool]]:
        current: dict[str, Any] = {
            "error": error,
            "failures": [{"package": p, "message": "HTTP 500"} for p in ("a", "b", "untried")],
        }
        updates.mark_retries(current, previous, ["a", "b"], 1000)
        return [(f["package"], "retry" in f) for f in current["failures"]]

    # The first time, but not one this check didn't try
    assert failures({}) == [("a", True), ("b", True), ("untried", False)]
    # a failed the last time as well, its second check included
    assert failures({"failures": [{"package": "a", "retry": "x"}]})[:2] == [("a", False), ("b", True)]
    # Without a network everything fails: the service tries again, and that failure doesn't count
    assert not any(retry for _, retry in failures({}, "No package could be checked"))
    assert failures({"failures": [{"package": "a"}], "error": "No package"})[0] == ("a", True)


def test_state_schedules_the_second_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """From the first failure to the tray's report, and back once it works."""
    package(tmp_path, "good", "1", "")
    package(tmp_path, "bad", "1", "")
    path, timers = tmp_path / "state" / "updates.json", []
    broken = {"bad"}

    def check(checkout: Checkout, packages: list[str]) -> dict[str, Any]:
        failed = [p for p in packages if p in broken]
        error = "No package could be checked" if len(failed) == len(packages) else None
        found = [{"package": p, "message": "HTTP 500"} for p in failed]
        return {"results": True, "failed": failed, "failures": found, "error": error}

    monkeypatch.setattr("pkgkiln.state.state_file", lambda: path)
    monkeypatch.setattr(updates, "check", check)
    monkeypatch.setattr(updates, "checked_packages", lambda c, packages: list(packages) or ["bad", "good"])
    monkeypatch.setattr("pkgkiln.maintainers.notes", lambda packages: [])
    monkeypatch.setattr(updates, "upstream_notes", lambda *_: [])
    monkeypatch.setattr(updates, "watch_notes", lambda *_: [])
    monkeypatch.setattr(Checkout, "package_dirs", lambda self: [])
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: None)
    monkeypatch.setattr(updates, "schedule_retry", lambda root, packages, *_: timers.append(packages))
    checkout = Checkout(tmp_path, tmp_path)

    def failures() -> list[dict[str, Any]]:
        return list(json.loads(path.read_text())["failures"])

    assert updates.run_state(checkout, [], True) == 0
    assert timers == [["bad"]] and "retry" in failures()[0]
    # The second check fails too: reported, not tried a third time, and no failure of the whole check
    assert updates.run_state(checkout, ["bad"], True) == 0
    assert timers == [["bad"]] and "retry" not in failures()[0]
    broken.clear()
    assert updates.run_state(checkout, ["bad"], True) == 0
    assert failures() == []
    # By hand nothing is scheduled
    broken.add("bad")
    assert updates.run_state(checkout, [], False) == 0
    assert timers == [["bad"]] and "retry" not in failures()[0]


def test_summary() -> None:
    state = {
        "updates": [{"package": "a", "current": "1", "new": "2"}],
        "failures": [{"package": "b", "message": "HTTP 500"}],
        "rate_limited": {"packages": ["c"], "retry": "12:00"},
        "maintainers": [{"folder": "d", "message": "not on the AUR yet: push it"}],
        "watches": [{"folder": "e", "reference": "archpkg f", "message": "e can move (1-1 in extra)"}],
        "error": None,
    }
    assert updates.summary(state) == [
        "a 1 -> 2",
        "b: check failed: HTTP 500",
        "GitHub's rate limit, checked again at 12:00: c",
        "d: not on the AUR yet: push it",
        "e: e can move (1-1 in extra)",
    ]


def test_quoting_of_the_installed_files() -> None:
    assert tray.unit_value('/home/a "b"/100%') == '/home/a \\"b\\"/100%%'
    assert tray.exec_argument("/home/a b/pkgkiln-dev") == '"/home/a b/pkgkiln-dev"'
    # quoted for the Exec key, then the backslashes once more for the string value
    assert tray.exec_argument('/x/$y"z') == '"/x/\\\\$y\\\\"z"'


def package(root: Path, pkgbase: str, pkgver: str, config: str) -> str:
    (root / pkgbase).mkdir()
    (root / pkgbase / ".SRCINFO").write_text(
        f"pkgbase = {pkgbase}\n\tpkgver = {pkgver}\n\tpkgrel = 1\n\npkgname = {pkgbase}\n"
    )
    (root / pkgbase / ".nvchecker.toml").write_text(config)
    return pkgbase


def test_config_problem() -> None:
    assert updates.config_problem({"a": {"source": "github"}, "a:extra": {}}, "a") == ""
    assert "non-pkgbase section" in updates.config_problem({"a": {}, "b": {}}, "a")
    assert "missing pkgbase section" in updates.config_problem({"a:extra": {}}, "a")
    assert "restricted property" in updates.config_problem({"a": {"token": "x"}}, "a")
    assert "'cmd' source" in updates.config_problem({"a": {"source": "cmd"}}, "a")


def test_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [
        package(tmp_path, "current", "1.0", '[current]\nsource = "x"\n'),
        package(tmp_path, "outdated", "1.0", '[outdated]\nsource = "x"\n'),
        package(tmp_path, "newer", "2.0", '[newer]\nsource = "x"\n'),
        package(tmp_path, "meta", "1.0", '[meta]\nsource = "manual"\n'),
        package(tmp_path, "broken", "1.0", '[broken]\nsource = "x"\n'),
        package(tmp_path, "silent", "1.0", '[silent]\nsource = "x"\n'),
        package(tmp_path, "unsafe", "1.0", '[unsafe]\nsource = "cmd"\n'),
        package(tmp_path, "invalid", "1.0", "[invalid\n"),
    ]
    joined: list[str] = []

    def nvchecker(files: list[str]) -> tuple[dict[str, str], dict[str, str], str]:
        joined.extend(files)
        found = {"current": "1.0", "outdated": "1.1", "newer": "1.5", "meta": "None"}
        return found, {"broken": "unexpected error happened: HTTPError(500)"}, ""

    monkeypatch.setattr(updates, "nvchecker", nvchecker)
    found = updates.versions(Checkout(tmp_path, tmp_path), names)
    assert isinstance(found, list)
    results = {r["pkgbase"]: r for r in found}
    # Only the files pkgctl would check are passed on
    assert len(joined) == 6
    assert list(results) == names
    assert (results["current"]["status"], results["current"]["out_of_date"]) == ("success", False)
    assert results["outdated"]["out_of_date"] and results["outdated"]["upstream_version"] == "1.1"
    assert results["newer"]["status"] == "warning"
    assert results["meta"]["upstream_version"] == "1.0"
    assert results["broken"]["message"] == "unexpected error happened: HTTPError(500)"
    assert results["silent"]["message"] == "failed to select pkgbase result from output"
    assert "'cmd' source" in results["unsafe"]["message"]
    assert results["invalid"]["message"].startswith("invalid .nvchecker.toml")
    assert updates.report(list(results.values()))[-1] == "Summary: Up-to-date 3, Failure 4, Out-of-date 1"


def test_nvchecker_events(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        {"name": "a", "event": "updated", "version": "1.2", "level": "info"},
        {"name": "b", "event": "no source specified", "level": "error"},
        {
            "name": "b",
            "event": "no-result",
            "error": "GetVersionError('no source specified')",
            "level": "error",
        },
        {"name": "c", "event": "ignoring invalid version", "level": "warning"},
    ]
    output = "\n".join(json.dumps(line) for line in lines)

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
        return subprocess.CompletedProcess(command, 0, "", output)

    monkeypatch.setattr(subprocess, "run", run)
    found, errors, failure = updates.nvchecker(["[a]\n"])
    assert found == {"a": "1.2"}
    assert errors == {"b": "no-result: GetVersionError('no source specified')"}
    assert failure == ""


def make_package(root: Path, pkgbuild: str, nvchecker: str = "") -> Checkout:
    """A checkout with one package, app, of a PKGBUILD's lines after its pkgver and pkgrel."""
    folder = root / "packages" / "aur" / "app"
    folder.mkdir(parents=True)
    (folder / "PKGBUILD").write_text(f"pkgname=app\npkgver=1.0\npkgrel=1\n{pkgbuild}")
    (folder / ".SRCINFO").write_text("pkgbase = app\n\tpkgver = 1.0\n\tpkgrel = 1\n\npkgname = app\n")
    (folder / ".nvchecker.toml").write_text(f'[app]\nsource = "git"\n{nvchecker}')
    (root / "pins.toml").write_text("")
    (root / "pkgkiln.toml").write_text("")
    return Checkout(root, root)


WATCH = '\n["app:_libver"]\nsource = "git"\n'


@pytest.mark.parametrize(
    ("pkgbuild", "nvchecker", "problem"),
    [
        ("_libver=2.0\n", "", "nothing watches _libver"),
        ("_libver=2.0\n", WATCH, ""),
        ("# Its library\n# version: the one its Makefile names\n_libver=2.0\n_x2tver='v2+1'\n", "", ""),
        # A comment holds for the versions right below it only, and needs a reason
        ("# version: the one its Makefile names\n_libver=2.0\n\n_toolver=3\n", "", "watches _toolver"),
        ("# version:\n_libver=2.0\n", "", "nothing watches _libver"),
        # One or the other, and no section that is left over
        ("# version: the last 2.x\n_libver=2.0\n", WATCH, "both a # version: and a section"),
        ("", WATCH, "no _libver=… with a version"),
        # What follows from pkgver, and what isn't a version
        ('_tagver="v$pkgver"\n_sdkver=${pkgver%.*}\n_server=example\n_commit=1234\n', "", ""),
    ],
)
def test_unwatched(tmp_path: Path, pkgbuild: str, nvchecker: str, problem: str) -> None:
    checkout = make_package(tmp_path, pkgbuild, nvchecker)
    found = updates.unwatched(checkout, "packages/aur/app")
    assert len(found) == (1 if problem else 0) and problem in "".join(found)


def test_other_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = make_package(tmp_path, "_libver=2.0\n", WATCH)
    found, errors = {"app": "1.0", "app:_libver": "2.1"}, dict[str, str]()
    monkeypatch.setattr(updates, "nvchecker", lambda files: (found, errors, ""))
    results = updates.versions(checkout, ["packages/aur/app"])
    assert isinstance(results, list)
    assert not results[0]["out_of_date"]
    assert results[0]["others"] == [
        {"variable": "_libver", "local_version": "2.0", "upstream_version": "2.1"}
    ]
    assert updates.report(results) == [
        "Out-of-date",
        "  app: upgrade _libver from 2.0 to 2.1",
        "Summary: Out-of-date 1",
    ]
    state = updates.check(checkout, ["packages/aur/app"])
    assert state["updates"] == [{"package": "app", "variable": "_libver", "current": "2.0", "new": "2.1"}]
    # An older one isn't an update; one that can't be checked fails the package, whose entries stay
    found["app:_libver"] = "1.9"
    assert updates.check(checkout, ["packages/aur/app"])["updates"] == []
    errors["app:_libver"] = "no network"
    state = updates.check(checkout, ["packages/aur/app"])
    assert state["failures"] == [{"package": "app", "message": "_libver: no network"}]


def test_upgrade_of_another_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import pins, upstream

    checkout = make_package(tmp_path, '_libver="2.0"\n', WATCH)
    found = {"app": "1.0", "app:_libver": "2.1"}
    monkeypatch.setattr(updates, "nvchecker", lambda files: (found, {}, ""))
    monkeypatch.setattr(pins, "require", lambda *args: None)
    monkeypatch.setattr(pins, "refresh", lambda package: None)
    monkeypatch.setattr(pins, "update_checksums", lambda package: None)
    monkeypatch.setattr(upstream, "run_upstream", lambda *args: 0)
    pkgbuild = tmp_path / "packages" / "aur" / "app" / "PKGBUILD"
    # On its own: a rebuild
    assert pins.run_upgrade(checkout, ["packages/aur/app"]) == 0
    assert pkgbuild.read_text() == 'pkgname=app\npkgver=1.0\npkgrel=2\n_libver="2.1"\n'
    # With the package's own
    found.update({"app": "1.1", "app:_libver": "2.2"})
    assert pins.run_upgrade(checkout, ["packages/aur/app"]) == 0
    assert pkgbuild.read_text() == 'pkgname=app\npkgver=1.1\npkgrel=1\n_libver="2.2"\n'
    assert [pins.raised_pkgrel(rel) for rel in ("1", "9", "1.1", "0.9")] == ["2", "10", "1.2", "0.10"]


def test_forget_pushed_keeps_other_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pkgkiln import state

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    other = {"package": "app", "variable": "_libver", "current": "2.0", "new": "2.1"}
    path = state.state_file()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"updates": [other, {"package": "app", "current": "1.0", "new": "1.1"}]}))
    state.forget_pushed("app", "1.1-1")
    assert json.loads(path.read_text())["updates"] == [other]
