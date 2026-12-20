"""The AUR's RPC client and the registries."""

import io
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from aur_packages import aurweb, registries
from aur_packages.repo import Checkout

SRCINFO = {
    "tool": "pkgbase = tool\n\tpkgver = 2\n\tpkgrel = 1\n\tpkgdesc = A tool\n\tmakedepends = cmake\n"
    "\tdepends = glibc\n\tdepends_x86_64 = lib32-nope\n\npkgname = tool\n",
    "split": "pkgbase = split\n\tpkgver = 1\n\tpkgrel = 3\n\tdepends = base\n\n"
    "pkgname = split-a\n\tprovides = libsplit=1\n\npkgname = split-b\n\tdepends = split-a\n",
}


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    for folder, text in SRCINFO.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "PKGBUILD").write_text("")
        (tmp_path / folder / ".SRCINFO").write_text(text)
    return Checkout(tmp_path, tmp_path)


def record(name: str, version: str = "1-1", base: str | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "Name": name,
        "Version": version,
        "PackageBase": base or name,
        "Description": f"{name}!",
        **fields,
    }


@pytest.fixture
def aur(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The AUR has tool (older), aurpkg, and prov which provides libsplit and virtual."""
    packages = {
        "tool": record("tool", "1-1"),
        "aurpkg": record("aurpkg", Depends=["tool", "virtual>=2"]),
        "prov": record("prov", Provides=["virtual=2"]),
    }
    calls: list[tuple[str, Any]] = []

    def call(path: str, data: Any = None) -> list[dict[str, Any]]:
        calls.append((path, data))
        if path == "info":
            return [packages[name] for _, name in data if name in packages]
        assert path == "search/virtual?by=provides"
        return [packages["prov"]]

    monkeypatch.setattr(aurweb, "call", call)
    monkeypatch.setattr(registries, "carch", lambda: "x86_64")
    return calls


def test_local_registry(checkout: Checkout, aur: list[tuple[str, Any]]) -> None:
    local = registries.LocalRegistry("ours", checkout)
    found = local.lookup(["tool", "split-b", "nope"])
    assert sorted(found) == ["split-b", "tool"]
    tool = found["tool"]
    # The host's arch-specific depends count
    assert (tool.version, tool.depends, tool.makedepends, tool.description) == (
        "2-1",
        ("glibc", "lib32-nope"),
        ("cmake",),
        "A tool",
    )
    # A split package's own depends over the pkgbase's
    assert found["split-b"].depends == ("split-a",) and found["split-b"].base == "split"
    assert [c.name for c in local.providers("libsplit")] == ["split-a"]


def test_registries_shadow_the_aur(checkout: Checkout, aur: list[tuple[str, Any]]) -> None:
    chain = registries.Registries.default(checkout)
    found = chain.lookup(["tool", "aurpkg", "nope"])
    # Ours shadows the AUR's older tool; aurpkg only the AUR has
    assert (found["tool"].registry, found["tool"].version) == ("ours", "2-1")
    assert (found["aurpkg"].registry, found["aurpkg"].depends) == ("aur", ("tool", "virtual>=2"))
    assert "nope" not in found
    # The AUR was asked only for what ours doesn't have, once
    chain.lookup(["aurpkg", "nope"])
    assert [names for path, names in aur if path == "info"] == [[("arg[]", "aurpkg"), ("arg[]", "nope")]]
    # Providers: ours first, else the AUR's
    assert [c.name for c in chain.providers("libsplit")] == ["split-a"]
    assert [c.name for c in chain.providers("virtual")] == ["prov"]


def test_rpc(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[urllib.request.Request] = []

    answers: list[object] = [
        {"type": "multiinfo", "results": [record("a")]},
        {"type": "error", "error": "Too many"},
    ]

    def urlopen(request: urllib.request.Request, timeout: int) -> io.BytesIO:
        requests.append(request)
        return io.BytesIO(json.dumps(answers.pop(0)).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("AUR_LOCATION", "https://aur.example.org/")
    assert aurweb.info(["a", "b"]) == {"a": record("a")}
    assert requests[0].full_url == "https://aur.example.org/rpc/v5/info"
    assert requests[0].data == b"arg%5B%5D=a&arg%5B%5D=b"
    with pytest.raises(aurweb.AurError, match="Too many"):
        aurweb.search("x", by="provides")
    with pytest.raises(ValueError, match="not a field"):
        aurweb.search("x", by="nope")
