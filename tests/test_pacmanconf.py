"""The place of our repositories in pacman.conf, as pacman's own parser reads it."""

import subprocess
from pathlib import Path

import pytest

from pkgkiln import build, pacmanconf

KEYS = "SigLevel = Required DatabaseOptional\nLocalFileSigLevel = Optional\n"
ARCH = "[core]\nServer = https://example.org/core\n\n[extra]\nServer = https://example.org/extra\n"


@pytest.fixture
def conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "pacman.conf"
    monkeypatch.setattr(pacmanconf, "PACMAN_CONF", path)
    monkeypatch.setattr(pacmanconf, "INCLUDES", tmp_path)
    pacmanconf.include_file("ours").write_text(pacmanconf.local_section("ours", Path("/srv/our repo")))
    return path


def parsed(conf: Path, *what: str) -> list[str]:
    command = ["pacman-conf", "--config", str(conf), *what]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert result.stderr == ""  # e.g. a setting of [options] in a repository's section
    return result.stdout.split()


@pytest.mark.parametrize(
    "before",
    [
        f"[options]\n{KEYS}\n{ARCH}",
        f"[options]\n{KEYS}\n# Arch Linux's\n{ARCH}",
        # The key settings below another repository, in a second [options]
        f"[options]\n[other]\nServer = https://example.org/o\n\n[options]\n{KEYS}\n{ARCH}",
    ],
)
def test_comes_first_and_leaves_the_key_settings_alone(conf: Path, before: str) -> None:
    conf.write_text(before)
    repositories, keys = parsed(conf, "--repo-list"), parsed(conf, "SigLevel")
    assert "DatabaseOptional" in keys
    conf.write_text(pacmanconf.with_include(before, "ours"))
    assert parsed(conf, "--repo-list") == ["ours", *repositories]
    # Ours requires a signed database, everything else is as before
    assert parsed(conf, "SigLevel") == keys
    assert "DatabaseRequired" in parsed(conf, "--repo", "ours", "SigLevel")
    assert parsed(conf, "--repo", "core", "SigLevel") == []  # the global one


def test_included_once(conf: Path) -> None:
    added = pacmanconf.with_include(f"[options]\n{KEYS}\n{ARCH}", "ours")
    assert pacmanconf.with_include(added, "ours") == added
    # Commented out is not included; a section of its own isn't doubled
    assert pacmanconf.with_include(added.replace("Include", "#Include"), "ours").count("\nInclude") == 1
    with pytest.raises(build.BuildError, match="of its own already"):
        pacmanconf.with_include(f"{ARCH}[ours]\nServer = https://example.org/x\n", "ours")


def test_renames_the_included_file(conf: Path) -> None:
    text = pacmanconf.with_include(f"[options]\n{KEYS}\n{ARCH}", "ours")
    conf.write_text(text)
    old, new = pacmanconf.include_file("ours"), pacmanconf.include_file("new")
    # Only another folder: pacman.conf stays as it is
    pacmanconf.write(pacmanconf.plan_rename("ours", "ours", Path("/srv/there")))
    assert conf.read_text() == text and "Server = file:///srv/there\n" in old.read_text()
    new.write_text("someone's")
    with pytest.raises(build.BuildError, match="already"):
        pacmanconf.plan_rename("ours", "new", None)
    new.unlink()
    pacmanconf.write(pacmanconf.plan_rename("ours", "new", None))
    assert not old.exists() and parsed(conf, "--repo-list") == ["new", "core", "extra"]
    assert parsed(conf, "--repo", "new", "Server") == ["file:///srv/there"]
