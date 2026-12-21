"""Tailoring the template to a package: its hooks and its typos entries."""

from pkgkiln import tailor

TYPOS = """\
[default]
extend-ignore-re = [
  # Names: two of them
  "\\\\bAlpha\\\\b",
  "\\\\bBeta\\\\b",
  # Another
  "\\\\bGamma\\\\b",
]

[files]
extend-exclude = [
  "*.patch",
]
"""


def files(**texts: str) -> list[tailor.File]:
    return [tailor.File(path, {"file", "text"}, text) for path, text in texts.items()]


def test_a_comment_stays_with_any_entry_of_its_group() -> None:
    out = tailor.typos(TYPOS, files(PKGBUILD="Beta"))
    assert '  # Names: two of them\n  "\\\\bBeta\\\\b",\n]' in out
    assert "Alpha" not in out and "Gamma" not in out and "# Another" not in out


def test_typos_skips_what_it_excludes() -> None:
    # A name only in a patch, which typos doesn't check, needs no entry
    assert "Gamma" not in tailor.typos(TYPOS, files(**{"fix.patch": "Gamma"}))
    assert "Gamma" in tailor.typos(TYPOS, files(**{"notes.txt": "Gamma"}))


def test_hook_filters() -> None:
    shell = tailor.File("tool.sh", {"file", "text", "shell"}, "")
    python = {"id": "ruff", "types": ["python"]}
    assert not tailor.hook_wanted(python, [shell])
    assert tailor.hook_wanted({"id": "shellcheck", "types": ["shell"]}, [shell])
    assert not tailor.hook_wanted({"id": "x", "types": ["shell"], "exclude": r"\.sh$"}, [shell])
    # Guards stay, whatever the files
    assert tailor.hook_wanted({"id": "no-downloads", "language": "fail", "files": r"\.zip$"}, [shell])
