"""The registry's configuration, pkgkiln.toml."""

import os
from pathlib import Path

import pytest

from aur_packages import registry


def test_defaults_without_the_file(tmp_path: Path) -> None:
    assert registry.load(tmp_path) == registry.Config(sections=("Other",), groups={}, plugins=())


def test_load(tmp_path: Path) -> None:
    (tmp_path / "pkgkiln.toml").write_text(
        '[readme]\nsections = ["Tools", "Other"]\n\n'
        '[build.groups]\nall = ["a", "b"]\n\n'
        '[plugins]\nenabled = ["dotnet"]\n'
    )
    config = registry.load(tmp_path)
    assert config.sections == ("Tools", "Other")
    assert config.groups == {"all": ("a", "b")}
    assert config.plugins == ("dotnet",)


def test_a_changed_file_is_read_again(tmp_path: Path) -> None:
    path = tmp_path / "pkgkiln.toml"
    path.write_text('[readme]\nsections = ["A"]\n')
    assert registry.load(tmp_path).sections == ("A",)
    path.write_text('[readme]\nsections = ["B"]\n')
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert registry.load(tmp_path).sections == ("B",)


def test_not_a_list_of_strings(tmp_path: Path) -> None:
    (tmp_path / "pkgkiln.toml").write_text('[build.groups]\nall = "a"\n')
    with pytest.raises(ValueError, match=r"build\.groups\.all isn't a list of strings"):
        registry.load(tmp_path)
