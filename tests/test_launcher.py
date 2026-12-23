"""Whose code runs: an installed pkgkiln its own, pkgkiln-dev and the symlinks a checkout's."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def programs(tmp_path: Path) -> Path:
    """An installed pkgkiln, pkgkiln-dev and a checkout, each of which says whose code runs."""
    for code, folder in (("installed", tmp_path / "lib"), ("checkout", tmp_path / "checkout")):
        (folder / "pkgkiln").mkdir(parents=True)
        (folder / "pkgkiln" / "__init__.py").touch()
        for name in ("launcher.py", "__main__.py"):
            shutil.copy(ROOT / "pkgkiln" / name, folder / "pkgkiln" / name)
        (folder / "pkgkiln" / "cli.py").write_text(
            "def run(root, cwd, argv, tool):\n"
            f"    print('{code}', tool, root.name, cwd.name, *argv)\n"
            "    return 0\n"
        )
    shutil.copy(ROOT / "pkgkiln-dev", tmp_path / "checkout" / "pkgkiln-dev")
    (tmp_path / "checkout" / "templates" / "package").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    for name, entry in (("pkgkiln", "main"), ("pkgkiln-dev", "main_dev")):
        script = tmp_path / "bin" / name
        script.write_text(
            f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(tmp_path / 'lib')!r})\n"
            f"from pkgkiln.launcher import {entry}\nsys.exit({entry}())\n"
        )
        script.chmod(0o755)
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "pkgkiln").symlink_to(tmp_path / "checkout" / "pkgkiln-dev")
    (tmp_path / "elsewhere").mkdir()
    return tmp_path


def test_whose_code_runs(programs: Path) -> None:
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("PKGKILN_", "PYTHONPATH"))}
    environment["PKGKILN_HOME"] = str(programs / "checkout")

    def says(*command: str, folder: str = "elsewhere") -> str:
        return subprocess.run(
            command, cwd=programs / folder, env=environment, capture_output=True, text=True, check=True
        ).stdout.rstrip("\n")

    installed, dev = (str(programs / "bin" / name) for name in ("pkgkiln", "pkgkiln-dev"))
    # The installed one's own code, on the checkout, with the folder it was called in
    assert says(installed, "up", "-n") == "installed pkgkiln checkout elsewhere up -n"
    # pkgkiln-dev maintains the checkout, with its code
    assert says(dev, "check") == "checkout pkgkiln-dev checkout elsewhere check"
    assert says(installed, "dev", "check") == "checkout pkgkiln-dev checkout elsewhere check"
    # From the checkout: its code, for both
    link = str(programs / "links" / "pkgkiln")
    assert says(link, "up") == "checkout pkgkiln checkout elsewhere up"
    module = says(sys.executable, "-m", "pkgkiln", "up", folder="checkout")
    assert module == "checkout pkgkiln checkout checkout up"
