"""Shared settings of the tests."""

import os

import pytest


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep git in the tests away from the repository the tests run in.

    The hooks run pytest from git commit, which exports GIT_DIR, GIT_INDEX_FILE and the like to them:
    inherited, they'd make the git of a test's temporary repository write to the real one's config
    and index instead.
    """
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def isolated_system_state(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep the tests away from the host's repositories that belong to root (/var/lib/pkgkiln/repos):
    a test's repository named like one of them would take its state for its own."""
    from pkgkiln import commit, repostate, system

    empty = tmp_path_factory.mktemp("system-state")
    for module in (system, repostate, commit):
        monkeypatch.setattr(module, "SYSTEM_STATE", empty)


@pytest.fixture(autouse=True)
def isolated_makepkg_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep signing away from the user's makepkg.conf, whose GPGKEY it would take otherwise: gpg's
    default key of the test's keyring instead (test_signing tests the real lookup)."""
    from pkgkiln import signing

    monkeypatch.setattr(signing, "makepkg_key", lambda: "")


@pytest.fixture(autouse=True)
def isolated_sources(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep the sources the tests download out of makepkg's folder: in a chroot build of pkgkiln-git,
    whose check() runs them, that's the package's own."""
    monkeypatch.setenv("SRCDEST", str(tmp_path_factory.mktemp("sources")))
