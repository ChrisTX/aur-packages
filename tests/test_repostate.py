"""A repository's state: its explicit packages."""

from pathlib import Path

import pytest

from pkgkiln import repostate, unneeded


def entries(*descs: tuple[str, list[str]]) -> dict[str, unneeded.Entry]:
    found = {}
    for name, depends in descs:
        text = f"%NAME%\n{name}\n\n%VERSION%\n1-1\n" + (
            ("\n%DEPENDS%\n" + "\n".join(depends) + "\n") if depends else ""
        )
        entry = unneeded.parse_desc(text)
        found[entry.name] = entry
    return found


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


def test_load_and_save(state_home: Path) -> None:
    state = repostate.RepoState.load("aur")
    assert not state.exists and state.explicit == set()
    state.mark_explicit(["app", "tool"])
    state.reviewed["app"] = {"commit": "0123abc", "maintainers": ["someone"]}
    state.save()
    assert state.path == state_home / "pkgkiln" / "repos" / "aur" / "state.json"
    again = repostate.RepoState.load("aur")
    assert again.exists
    assert again.explicit == {"app", "tool"}
    assert again.reviewed == {"app": {"commit": "0123abc", "maintainers": ["someone"]}}
    again.mark_dependency(["tool"])
    assert again.explicit == {"app"}


def test_unneeded_from_the_explicit_packages() -> None:
    # app needs lib to run, lib needs base; orphan nothing needs
    found = entries(("app", ["lib>=1"]), ("lib", ["base"]), ("base", []), ("orphan", []), ("tool", []))
    state = repostate.RepoState(Path("/nonexistent"), explicit={"app", "gone"})
    assert state.unneeded(found) == ["orphan", "tool"]
    assert state.unneeded(found, {"tool", "elsewhere"}) == ["orphan"]
    assert state.forget_missing(found) == ["gone"]
    assert state.explicit == {"app"}
